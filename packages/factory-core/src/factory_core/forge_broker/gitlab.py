"""GitLab REST API v4 Forge Broker implementation."""

from __future__ import annotations

import asyncio
import hmac
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal
from urllib.parse import quote

import httpx

from factory_core.forge_broker.base import (
    ApprovalEvidence,
    CodePushRequest,
    CommitStatusReport,
    DraftSpecPRRequest,
    FileChange,
    ForgeBrokerError,
    ForgeWebhookAuthError,
    MergeMethod,
    PRClosedEvent,
    PullRequestRef,
    PushEvent,
    encode_project_path,
    encode_ref_segment,
    has_unquoted_command_line,
    normalize_repo_file_path,
    parse_webhook_json,
    redact_secret,
    request_with_retry,
    resolve_secret_env,
    verify_matching_pr,
)

DEFAULT_GITLAB_API_URL = "https://gitlab.com/api/v4"
_GITLAB_BOT_USERNAME_RE = re.compile(r"\A(?:project|group)_\d+_bot(?:[0-9]+|_[0-9a-f]+)?\Z", re.IGNORECASE)
_GITLAB_DRAFT_PREFIX_RE = re.compile(r"\A(?:(?:\[draft\]|\(draft\)|draft:|draft(?=\s))\s*)+", re.IGNORECASE)
_GIT_SHA_RE = re.compile(r"\A[0-9a-f]{7,64}\Z")
_GITLAB_STATUS_MAP: dict[str, str] = {
    "pending": "pending",
    "success": "success",
    "failure": "failed",
    "error": "failed",
}


def _header_get(headers: Mapping[str, str], name: str) -> str:
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return ""


def _with_draft_prefix(title: str) -> str:
    stripped = title.strip()
    if _GITLAB_DRAFT_PREFIX_RE.match(stripped):
        return stripped
    return f"Draft: {stripped}"


def _without_draft_prefix(title: str) -> str:
    stripped = title.strip()
    cleaned = _GITLAB_DRAFT_PREFIX_RE.sub("", stripped).strip()
    if not cleaned:
        raise ForgeBrokerError("GitLab merge request title cannot be empty after removing Draft prefix.")
    return cleaned


def _valid_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


class GitLabForgeBroker:
    """Scoped GitLab REST v4 Forge Broker for GitLab.com and self-hosted GitLab CE/EE."""

    forge: Literal["gitlab"] = "gitlab"

    def __init__(
        self,
        *,
        owner: str,
        repo: str,
        token_env: str = "GITLAB_TOKEN",
        webhook_secret_env: str = "GITLAB_WEBHOOK_TOKEN",
        api_base_url: str = DEFAULT_GITLAB_API_URL,
        http_client: httpx.AsyncClient | None = None,
        host_env: Mapping[str, str] | None = None,
        allowed_approvers: Sequence[str] | None = None,
        max_retries: int = 3,
        retry_backoff_seconds: float = 0.5,
        max_retry_delay_seconds: float = 60.0,
    ) -> None:
        self.owner = owner.strip("/")
        self.repo = repo.strip("/")
        self.token_env = token_env
        self.webhook_secret_env = webhook_secret_env
        self.api_base_url = api_base_url.rstrip("/")
        self._encoded_project = encode_project_path(self.owner, self.repo)
        self._http_client = http_client
        self._owned_http_client: httpx.AsyncClient | None = None
        self._owned_client_loop: asyncio.AbstractEventLoop | None = None
        self._host_env = host_env
        self._allowed_approvers: frozenset[str] = frozenset(
            a.strip().lower() for a in (allowed_approvers or ()) if a.strip()
        )
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_retry_delay_seconds = max_retry_delay_seconds

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        loop = asyncio.get_running_loop()
        if self._owned_http_client is None or self._owned_http_client.is_closed or self._owned_client_loop is not loop:
            self._owned_http_client = httpx.AsyncClient(timeout=30.0)
            self._owned_client_loop = loop
        return self._owned_http_client

    async def aclose(self) -> None:
        """Close the broker-owned pooled httpx.AsyncClient if created."""
        if self._owned_http_client is not None and not self._owned_http_client.is_closed:
            await self._owned_http_client.aclose()
        self._owned_http_client = None
        self._owned_client_loop = None

    async def __aenter__(self) -> GitLabForgeBroker:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    def _is_approver_allowed(self, username: str) -> bool:
        # GitLab webhooks carry no project access-level role field; fail closed unless allowed_approvers is configured.
        if not self._allowed_approvers:
            return False
        return username.strip().lower() in self._allowed_approvers

    def __repr__(self) -> str:
        return (
            f"GitLabForgeBroker(owner={self.owner!r}, repo={self.repo!r}, "
            f"token_env={self.token_env!r}, api_base_url={self.api_base_url!r})"
        )

    def _project_url(self, suffix: str) -> str:
        return f"{self.api_base_url}/projects/{self._encoded_project}{suffix}"

    async def _request_raw(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> tuple[httpx.Response, str]:
        token = resolve_secret_env(self.token_env, self._host_env)
        headers = {"PRIVATE-TOKEN": token}
        client = self._get_client()
        response = await request_with_retry(
            client,
            method,
            url,
            headers=headers,
            json_body=json_body,
            params=params,
            secret=token,
            forge_label="GitLab",
            max_retries=self._max_retries,
            retry_backoff_seconds=self._retry_backoff_seconds,
            max_retry_delay_seconds=self._max_retry_delay_seconds,
        )
        return response, token

    @staticmethod
    def _decode_response(
        response: httpx.Response,
        *,
        method: str,
        token: str,
        raw_text: bool = False,
        expect_list: bool = False,
    ) -> Any:
        if response.status_code >= 400:
            # Redact the full response body before truncating so a token spanning offset 300 cannot leak.
            detail = redact_secret(response.text, token)[:300]
            raise ForgeBrokerError(f"GitLab API {method} failed with HTTP {response.status_code}: {detail}")
        if raw_text:
            return response.text
        if not response.content:
            return [] if expect_list else {}
        try:
            data = response.json()
        except ValueError:
            raise ForgeBrokerError("GitLab API returned invalid JSON.") from None
        if expect_list:
            if not isinstance(data, list):
                raise ForgeBrokerError("Unexpected non-list response from GitLab API.")
            return data
        if not isinstance(data, dict):
            raise ForgeBrokerError("Unexpected non-object response from GitLab API.")
        return data

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        raw_text: bool = False,
    ) -> Any:
        response, token = await self._request_raw(method, url, json_body=json_body, params=params)
        return self._decode_response(response, method=method, token=token, raw_text=raw_text)

    async def _request_list(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
    ) -> list[Any]:
        response, token = await self._request_raw(method, url, params=params)
        data = self._decode_response(response, method=method, token=token, expect_list=True)
        assert isinstance(data, list)
        return data

    def _verify_webhook_and_parse(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> dict[str, Any] | None:
        expected = resolve_secret_env(self.webhook_secret_env, self._host_env)
        token = _header_get(headers, "X-Gitlab-Token").strip()
        if not token or not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
            raise ForgeWebhookAuthError("GitLab webhook token verification failed.")

        payload = parse_webhook_json(raw_body)
        project = payload.get("project")
        if not isinstance(project, Mapping):
            return None
        path_with_ns = project.get("path_with_namespace")
        if not isinstance(path_with_ns, str) or path_with_ns.strip("/").lower() != f"{self.owner}/{self.repo}".lower():
            return None
        return payload

    def verify_and_parse_approval(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
        approval_label: str = "spec:approved",
        approval_command: str = "/approve-spec",
    ) -> ApprovalEvidence | None:
        """Verify X-Gitlab-Token (constant-time), approver allowlist, and project-scoped Option 1 evidence."""
        payload = self._verify_webhook_and_parse(headers=headers, raw_body=raw_body)
        if payload is None:
            return None

        kind = payload.get("object_kind")
        attrs = payload.get("object_attributes")
        user = payload.get("user")
        approver = user.get("username") if isinstance(user, Mapping) else None
        if (
            not isinstance(attrs, Mapping)
            or not isinstance(user, Mapping)
            or not isinstance(approver, str)
            or not approver
        ):
            return None
        if user.get("bot") is True or _GITLAB_BOT_USERNAME_RE.fullmatch(approver):
            return None
        if not self._is_approver_allowed(approver):
            return None
        user_id = user.get("id")

        if kind == "note" and attrs.get("noteable_type") == "MergeRequest":
            if attrs.get("system") is True or attrs.get("action") not in (None, "create"):
                return None
            note_text = attrs.get("note")
            if not isinstance(note_text, str) or not has_unquoted_command_line(note_text, approval_command):
                return None
            mr = payload.get("merge_request")
            iid = _valid_positive_int(mr.get("iid")) if isinstance(mr, Mapping) else None
            if not isinstance(mr, Mapping) or iid is None:
                return None
            if str(mr.get("state", "")).lower() != "opened":
                return None
            # Reject self-approval when both author_id and user.id are present.
            if user_id is not None and mr.get("author_id") is not None and user_id == mr.get("author_id"):
                return None
            last_commit = mr.get("last_commit")
            raw_sha = last_commit.get("id") if isinstance(last_commit, Mapping) else None
            head_sha = raw_sha if isinstance(raw_sha, str) and raw_sha else None
            return ApprovalEvidence(
                forge="gitlab",
                pr_number=iid,
                approver=approver,
                trigger="comment_command",
                head_sha=head_sha,
            )

        if kind == "merge_request" and attrs.get("action") == "update":
            if str(attrs.get("state", "")).lower() != "opened":
                return None
            if user_id is not None and attrs.get("author_id") is not None and user_id == attrs.get("author_id"):
                return None
            changes = payload.get("changes")
            if not isinstance(changes, Mapping) or not isinstance(changes.get("labels"), Mapping):
                return None
            prev_items = changes["labels"].get("previous") or []
            curr_items = changes["labels"].get("current") or []
            if not isinstance(prev_items, list) or not isinstance(curr_items, list):
                return None
            prev_names = {
                item["title"] for item in prev_items if isinstance(item, Mapping) and isinstance(item.get("title"), str)
            }
            curr_names = {
                item["title"] for item in curr_items if isinstance(item, Mapping) and isinstance(item.get("title"), str)
            }
            if approval_label in curr_names and approval_label not in prev_names:
                iid = _valid_positive_int(attrs.get("iid"))
                if iid is None:
                    return None
                last_commit = attrs.get("last_commit")
                raw_sha = last_commit.get("id") if isinstance(last_commit, Mapping) else None
                head_sha = raw_sha if isinstance(raw_sha, str) and raw_sha else None
                return ApprovalEvidence(
                    forge="gitlab",
                    pr_number=iid,
                    approver=approver,
                    trigger="label",
                    head_sha=head_sha,
                )
        return None

    def verify_and_parse_pr_closed(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> PRClosedEvent | None:
        """Verify X-Gitlab-Token and parse merge_request close/merge events."""
        payload = self._verify_webhook_and_parse(headers=headers, raw_body=raw_body)
        if payload is None:
            return None
        if payload.get("object_kind") != "merge_request":
            return None
        attrs = payload.get("object_attributes")
        if not isinstance(attrs, Mapping):
            return None
        action = str(attrs.get("action") or "").lower()
        state = str(attrs.get("state") or "").lower()
        if action not in ("close", "merge") and not (action == "" and state in ("closed", "merged")):
            return None
        iid = _valid_positive_int(attrs.get("iid"))
        if iid is None:
            return None
        raw_branch = attrs.get("source_branch")
        branch = raw_branch if isinstance(raw_branch, str) and raw_branch else None
        return PRClosedEvent(
            forge="gitlab",
            pr_number=iid,
            merged=(action == "merge" or state == "merged"),
            branch=branch,
        )

    def verify_and_parse_push(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> PushEvent | None:
        """Verify X-Gitlab-Token and parse GitLab Push Hook branch push events (ignoring tags and deletions)."""
        payload = self._verify_webhook_and_parse(headers=headers, raw_body=raw_body)
        if payload is None:
            return None
        if payload.get("object_kind") != "push":
            return None
        if _header_get(headers, "X-Gitlab-Event").strip().lower() != "push hook":
            return None
        ref = payload.get("ref")
        if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
            return None
        branch = ref[len("refs/heads/") :].strip()
        if not branch:
            return None
        raw_after = payload.get("after")
        if isinstance(raw_after, str) and raw_after.strip():
            after_clean = raw_after.strip().lower()
            if set(after_clean) == {"0"}:
                return None
            raw_sha: Any = after_clean
        else:
            raw_sha = payload.get("checkout_sha")
        if not isinstance(raw_sha, str):
            return None
        commit_sha = raw_sha.strip().lower()
        if not _GIT_SHA_RE.fullmatch(commit_sha) or set(commit_sha) == {"0"}:
            return None
        project = payload.get("project")
        path_with_ns = project.get("path_with_namespace") if isinstance(project, Mapping) else None
        if not isinstance(path_with_ns, str) or not path_with_ns.strip("/"):
            return None
        return PushEvent(
            forge="gitlab",
            repo_slug=path_with_ns.strip("/").lower(),
            ref=ref,
            branch=branch,
            commit_sha=commit_sha,
        )

    async def get_pr_head_sha(self, pr_number: int) -> str:
        """Fetch the live head commit SHA of a GitLab merge request."""
        data = await self._request("GET", self._project_url(f"/merge_requests/{pr_number}"))
        sha = data.get("sha")
        if not isinstance(sha, str) or not sha:
            raise ForgeBrokerError(f"GitLab MR !{pr_number} response is missing sha.")
        return sha

    async def get_file_contents(self, ref: str, path: str) -> str:
        normalized = normalize_repo_file_path(path)
        encoded_file = quote(normalized, safe="")
        text = await self._request(
            "GET",
            self._project_url(f"/repository/files/{encoded_file}/raw"),
            params={"ref": ref},
            raw_text=True,
        )
        return str(text)

    async def _get_file_last_commit_id(self, *, ref: str, path: str) -> str:
        """Fetch the per-file X-Gitlab-Last-Commit-Id required by GitLab's commit actions API."""
        normalized = normalize_repo_file_path(path)
        encoded_file = quote(normalized, safe="")
        response, token = await self._request_raw(
            "HEAD",
            self._project_url(f"/repository/files/{encoded_file}"),
            params={"ref": ref},
        )
        if response.status_code >= 400:
            detail = redact_secret(response.text, token)[:300]
            raise ForgeBrokerError(
                f"GitLab API HEAD failed with HTTP {response.status_code} for '{normalized}': {detail}"
            )
        commit_id = response.headers.get("X-Gitlab-Last-Commit-Id", "").strip()
        if not commit_id:
            raise ForgeBrokerError(
                f"GitLab file metadata for '{normalized}' at '{ref}' is missing X-Gitlab-Last-Commit-Id."
            )
        return commit_id

    @staticmethod
    def _build_actions(
        files: list[FileChange],
        *,
        last_commit_ids: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        for change in files:
            entry: dict[str, Any] = {"action": change.action, "file_path": change.path}
            if change.action != "delete":
                entry["content"] = change.content
            if last_commit_ids and change.action in ("update", "delete") and change.path in last_commit_ids:
                entry["last_commit_id"] = last_commit_ids[change.path]
            actions.append(entry)
            if change.executable and change.action != "delete":
                actions.append({"action": "chmod", "file_path": change.path, "execute_filemode": True})
        return actions

    async def _find_open_mr_for_branch(self, branch: str, base_branch: str) -> PullRequestRef | None:
        items = await self._request_list(
            "GET",
            self._project_url("/merge_requests"),
            params={"source_branch": branch, "target_branch": base_branch, "state": "opened"},
        )
        for item in items:
            if not isinstance(item, Mapping):
                continue
            iid = _valid_positive_int(item.get("iid"))
            sha = item.get("sha")
            url = item.get("web_url")
            if iid is not None and isinstance(sha, str) and sha and isinstance(url, str) and url:
                return PullRequestRef(
                    forge="gitlab",
                    owner=self.owner,
                    repo=self.repo,
                    number=iid,
                    branch=branch,
                    head_sha=sha,
                    url=url,
                    draft=bool(item.get("draft", True)),
                )
        return None

    async def open_draft_pr(self, request: DraftSpecPRRequest) -> PullRequestRef:
        target_title = _with_draft_prefix(request.title) if request.draft else _without_draft_prefix(request.title)
        commit_resp, commit_token = await self._request_raw(
            "POST",
            self._project_url("/repository/commits"),
            json_body={
                "branch": request.branch,
                "start_branch": request.base_branch,
                "commit_message": request.commit_message,
                "actions": self._build_actions(request.files),
            },
        )
        if commit_resp.status_code == 400 and "already exists" in commit_resp.text.lower():
            existing = await self._find_open_mr_for_branch(request.branch, request.base_branch)
            if existing is not None:
                return existing
            encoded_branch = encode_ref_segment(request.branch, label="branch")
            branch_data = await self._request("GET", self._project_url(f"/repository/branches/{encoded_branch}"))
            commit_obj = branch_data.get("commit") if isinstance(branch_data, Mapping) else None
            existing_msg = str(commit_obj.get("message", "")).strip() if isinstance(commit_obj, Mapping) else ""
            existing_sha = str(commit_obj.get("id", "")) if isinstance(commit_obj, Mapping) else ""
            if not existing_sha or existing_msg != request.commit_message.strip():
                raise ForgeBrokerError(
                    f"GitLab branch '{request.branch}' already exists with unexpected commit {existing_sha or 'unknown'}."
                )
            head_sha = existing_sha
        else:
            commit_data = self._decode_response(commit_resp, method="POST", token=commit_token)
            head_sha = str(commit_data["id"])

        mr_resp, mr_token = await self._request_raw(
            "POST",
            self._project_url("/merge_requests"),
            json_body={
                "source_branch": request.branch,
                "target_branch": request.base_branch,
                "title": target_title,
                "description": request.body,
            },
        )
        if mr_resp.status_code == 409:
            existing = await self._find_open_mr_for_branch(request.branch, request.base_branch)
            if existing is not None:
                return existing
        mr_data = self._decode_response(mr_resp, method="POST", token=mr_token)
        return PullRequestRef(
            forge="gitlab",
            owner=self.owner,
            repo=self.repo,
            number=int(mr_data["iid"]),
            branch=request.branch,
            head_sha=head_sha,
            url=str(mr_data["web_url"]),
            draft=bool(mr_data.get("draft", request.draft)),
        )

    async def push_and_mark_ready(self, request: CodePushRequest) -> PullRequestRef:
        verify_matching_pr(request.pr, forge=self.forge, owner=self.owner, repo=self.repo)
        encoded_branch = encode_ref_segment(request.pr.branch, label="branch")
        branch_data = await self._request("GET", self._project_url(f"/repository/branches/{encoded_branch}"))
        live_sha = str(branch_data["commit"]["id"])
        if live_sha != request.expected_head_sha:
            raise ForgeBrokerError(
                f"Branch head moved ({live_sha} != expected {request.expected_head_sha}); aborting push."
            )
        per_file_commit_ids: dict[str, str] = {}
        for change in request.files:
            if change.action in ("update", "delete"):
                per_file_commit_ids[change.path] = await self._get_file_last_commit_id(
                    ref=request.expected_head_sha,
                    path=change.path,
                )
        commit_data = await self._request(
            "POST",
            self._project_url("/repository/commits"),
            json_body={
                "branch": request.pr.branch,
                "commit_message": request.commit_message,
                "actions": self._build_actions(request.files, last_commit_ids=per_file_commit_ids),
            },
        )
        parent_ids = commit_data.get("parent_ids")
        if not isinstance(parent_ids, list) or request.expected_head_sha not in parent_ids:
            raise ForgeBrokerError(
                f"GitLab commit parent mismatch ({parent_ids} missing {request.expected_head_sha}); aborting."
            )
        new_sha = str(commit_data["id"])
        target_title = _without_draft_prefix(request.title) if request.mark_ready else _with_draft_prefix(request.title)
        updated_mr = await self._request(
            "PUT",
            self._project_url(f"/merge_requests/{request.pr.number}"),
            json_body={"title": target_title},
        )
        if request.mark_ready and updated_mr.get("draft") is True:
            raise ForgeBrokerError(f"GitLab MR !{request.pr.number} remained in draft state after title update.")
        draft = bool(updated_mr.get("draft", not request.mark_ready))
        return request.pr.model_copy(update={"head_sha": new_sha, "draft": draft})

    async def set_commit_status(self, report: CommitStatusReport) -> None:
        encoded_sha = encode_ref_segment(report.sha, label="commit SHA")
        body: dict[str, Any] = {
            "state": _GITLAB_STATUS_MAP[report.state],
            "name": report.context,
            "description": report.description,
        }
        if report.target_url:
            body["target_url"] = report.target_url
        response, token = await self._request_raw("POST", self._project_url(f"/statuses/{encoded_sha}"), json_body=body)
        if response.status_code == 400 and "cannot transition status" in response.text.lower():
            return
        self._decode_response(response, method="POST", token=token)

    async def merge_pr(
        self,
        pr: PullRequestRef,
        *,
        expected_sha: str,
        method: MergeMethod = "squash",
        delete_branch: bool = True,
    ) -> str:
        verify_matching_pr(pr, forge=self.forge, owner=self.owner, repo=self.repo)
        if method == "rebase":
            raise ForgeBrokerError("GitLab REST v4 merge endpoint does not support merge method 'rebase'.")
        clean_sha = expected_sha.strip()
        if not clean_sha:
            raise ForgeBrokerError("expected_sha is required to guard against blind merges.")
        data = await self._request(
            "PUT",
            self._project_url(f"/merge_requests/{pr.number}/merge"),
            json_body={
                "sha": clean_sha,
                "squash": method == "squash",
                "should_remove_source_branch": delete_branch,
            },
        )
        if data.get("state") != "merged":
            raise ForgeBrokerError(f"GitLab did not merge MR !{pr.number} (state={data.get('state')!r}).")
        return str(data.get("merge_commit_sha") or data.get("squash_commit_sha") or data.get("sha") or "")
