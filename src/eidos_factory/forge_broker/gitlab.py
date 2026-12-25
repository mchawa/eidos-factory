"""GitLab REST API v4 Forge Broker implementation."""

from __future__ import annotations

import hmac
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal
from urllib.parse import quote

import httpx

from eidos_factory.forge_broker.base import (
    ApprovalEvidence,
    CodePushRequest,
    CommitStatusReport,
    DraftSpecPRRequest,
    FileChange,
    ForgeBrokerError,
    ForgeWebhookAuthError,
    MergeMethod,
    PullRequestRef,
    encode_project_path,
    encode_ref_segment,
    has_unquoted_command_line,
    normalize_repo_file_path,
    parse_webhook_json,
    redact_secret,
    resolve_secret_env,
    verify_matching_pr,
)

DEFAULT_GITLAB_API_URL = "https://gitlab.com/api/v4"
_GITLAB_BOT_USERNAME_RE = re.compile(r"\A(?:project|group)_\d+_bot(?:[0-9]+|_[0-9a-f]+)?\Z", re.IGNORECASE)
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
    if stripped.lower().startswith("draft:"):
        return stripped
    return f"Draft: {stripped}"


def _without_draft_prefix(title: str) -> str:
    stripped = title.strip()
    if stripped.lower().startswith("draft:"):
        return stripped[6:].strip()
    return stripped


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
    ) -> None:
        self.owner = owner.strip("/")
        self.repo = repo.strip("/")
        self.token_env = token_env
        self.webhook_secret_env = webhook_secret_env
        self.api_base_url = api_base_url.rstrip("/")
        self._encoded_project = encode_project_path(self.owner, self.repo)
        self._http_client = http_client
        self._host_env = host_env
        self._allowed_approvers: frozenset[str] = frozenset(
            a.strip().lower() for a in (allowed_approvers or ()) if a.strip()
        )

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

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        raw_text: bool = False,
    ) -> Any:
        token = resolve_secret_env(self.token_env, self._host_env)
        headers = {"PRIVATE-TOKEN": token}
        try:
            if self._http_client is not None:
                response = await self._http_client.request(method, url, headers=headers, json=json_body, params=params)
            else:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    response = await client.request(method, url, headers=headers, json=json_body, params=params)
        except httpx.HTTPError as exc:
            raise ForgeBrokerError(redact_secret(f"GitLab API transport error: {exc}", token)) from None

        if response.status_code >= 400:
            # Redact the full response body before truncating so a token spanning offset 300 cannot leak.
            detail = redact_secret(response.text, token)[:300]
            raise ForgeBrokerError(f"GitLab API {method} failed with HTTP {response.status_code}: {detail}")
        if raw_text:
            return response.text
        if not response.content:
            return {}
        try:
            data = response.json()
        except ValueError:
            raise ForgeBrokerError("GitLab API returned invalid JSON.") from None
        if not isinstance(data, dict):
            raise ForgeBrokerError("Unexpected non-object response from GitLab API.")
        return data

    def verify_and_parse_approval(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
        approval_label: str = "spec:approved",
        approval_command: str = "/approve-spec",
    ) -> ApprovalEvidence | None:
        """Verify X-Gitlab-Token (constant-time), approver allowlist, and project-scoped Option 1 evidence."""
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

    @staticmethod
    def _build_actions(files: list[FileChange], *, last_commit_id: str | None = None) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        for change in files:
            entry: dict[str, Any] = {"action": change.action, "file_path": change.path}
            if change.action != "delete":
                entry["content"] = change.content
            if last_commit_id and change.action in ("update", "delete"):
                entry["last_commit_id"] = last_commit_id
            actions.append(entry)
        return actions

    async def open_draft_pr(self, request: DraftSpecPRRequest) -> PullRequestRef:
        commit_data = await self._request(
            "POST",
            self._project_url("/repository/commits"),
            json_body={
                "branch": request.branch,
                "start_branch": request.base_branch,
                "commit_message": request.commit_message,
                "actions": self._build_actions(request.files),
            },
        )
        mr_data = await self._request(
            "POST",
            self._project_url("/merge_requests"),
            json_body={
                "source_branch": request.branch,
                "target_branch": request.base_branch,
                "title": _with_draft_prefix(request.title),
                "description": request.body,
            },
        )
        return PullRequestRef(
            forge="gitlab",
            owner=self.owner,
            repo=self.repo,
            number=int(mr_data["iid"]),
            branch=request.branch,
            head_sha=str(commit_data["id"]),
            url=str(mr_data["web_url"]),
            draft=bool(mr_data.get("draft", True)),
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
        commit_data = await self._request(
            "POST",
            self._project_url("/repository/commits"),
            json_body={
                "branch": request.pr.branch,
                "commit_message": request.commit_message,
                "actions": self._build_actions(request.files, last_commit_id=request.expected_head_sha),
            },
        )
        parent_ids = commit_data.get("parent_ids")
        if not isinstance(parent_ids, list) or request.expected_head_sha not in parent_ids:
            raise ForgeBrokerError(
                f"GitLab commit parent mismatch ({parent_ids} missing {request.expected_head_sha}); aborting."
            )
        new_sha = str(commit_data["id"])
        target_title = _without_draft_prefix(request.title) if request.mark_ready else _with_draft_prefix(request.title)
        await self._request(
            "PUT",
            self._project_url(f"/merge_requests/{request.pr.number}"),
            json_body={"title": target_title},
        )
        return request.pr.model_copy(update={"head_sha": new_sha, "draft": not request.mark_ready})

    async def set_commit_status(self, report: CommitStatusReport) -> None:
        encoded_sha = encode_ref_segment(report.sha, label="commit SHA")
        body: dict[str, Any] = {
            "state": _GITLAB_STATUS_MAP[report.state],
            "name": report.context,
            "description": report.description,
        }
        if report.target_url:
            body["target_url"] = report.target_url
        await self._request("POST", self._project_url(f"/statuses/{encoded_sha}"), json_body=body)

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
        return str(data.get("merge_commit_sha") or data.get("squash_commit_sha") or "")
