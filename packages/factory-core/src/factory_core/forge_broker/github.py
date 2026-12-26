"""GitHub REST v3 / GraphQL Forge Broker implementation."""

from __future__ import annotations

import asyncio
import base64
import hashlib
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
    encode_ref_segment,
    has_unquoted_command_line,
    normalize_repo_file_path,
    parse_webhook_json,
    redact_secret,
    request_with_retry,
    resolve_secret_env,
    verify_matching_pr,
)

DEFAULT_GITHUB_API_URL = "https://api.github.com"
_GITHUB_MAINTAINER_ASSOCIATIONS: frozenset[str] = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_GIT_SHA_RE = re.compile(r"\A[0-9a-f]{7,64}\Z")


def _header_get(headers: Mapping[str, str], name: str) -> str:
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return ""


def _graphql_url_from_rest(rest_base_url: str) -> str:
    base = rest_base_url.rstrip("/")
    if base.endswith("/api/v3"):
        return f"{base[:-7]}/api/graphql"
    return f"{base}/graphql"


def _valid_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


class GitHubForgeBroker:
    """Scoped GitHub Forge Broker using env-referenced credentials and zero shell git tokens."""

    forge: Literal["github"] = "github"

    def __init__(
        self,
        *,
        owner: str,
        repo: str,
        token_env: str = "GITHUB_TOKEN",
        webhook_secret_env: str = "GITHUB_WEBHOOK_SECRET",
        api_base_url: str = DEFAULT_GITHUB_API_URL,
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

    async def __aenter__(self) -> GitHubForgeBroker:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    def _is_approver_allowed(self, login: str) -> bool:
        if not self._allowed_approvers:
            return True
        return login.strip().lower() in self._allowed_approvers

    def __repr__(self) -> str:
        return (
            f"GitHubForgeBroker(owner={self.owner!r}, repo={self.repo!r}, "
            f"token_env={self.token_env!r}, api_base_url={self.api_base_url!r})"
        )

    def _repo_path(self, suffix: str) -> str:
        owner_seg = quote(self.owner, safe="")
        repo_seg = quote(self.repo, safe="")
        return f"{self.api_base_url}/repos/{owner_seg}/{repo_seg}{suffix}"

    async def _request_raw(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> tuple[httpx.Response, str]:
        token = resolve_secret_env(self.token_env, self._host_env)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        client = self._get_client()
        response = await request_with_retry(
            client,
            method,
            url,
            headers=headers,
            json_body=json_body,
            params=params,
            secret=token,
            forge_label="GitHub",
            max_retries=self._max_retries,
            retry_backoff_seconds=self._retry_backoff_seconds,
            max_retry_delay_seconds=self._max_retry_delay_seconds,
        )
        return response, token

    @staticmethod
    def _decode_json_response(
        response: httpx.Response,
        *,
        method: str,
        token: str,
        allow_statuses: tuple[int, ...] = (),
        expect_list: bool = False,
    ) -> Any:
        if response.status_code in allow_statuses:
            return [] if expect_list else {}
        if response.status_code >= 400:
            # Redact the full response body before truncating so a token spanning offset 300 cannot leak.
            detail = redact_secret(response.text, token)[:300]
            raise ForgeBrokerError(f"GitHub API {method} failed with HTTP {response.status_code}: {detail}")
        if not response.content:
            return [] if expect_list else {}
        try:
            data = response.json()
        except ValueError:
            raise ForgeBrokerError("GitHub API returned invalid JSON.") from None
        if expect_list:
            if not isinstance(data, list):
                raise ForgeBrokerError("Unexpected non-list response from GitHub API.")
            return data
        if not isinstance(data, dict):
            raise ForgeBrokerError("Unexpected non-object response from GitHub API.")
        return data

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        allow_statuses: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        response, token = await self._request_raw(method, url, json_body=json_body, params=params)
        data = self._decode_json_response(response, method=method, token=token, allow_statuses=allow_statuses)
        assert isinstance(data, dict)
        return data

    async def _request_list(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
    ) -> list[Any]:
        response, token = await self._request_raw(method, url, params=params)
        data = self._decode_json_response(response, method=method, token=token, expect_list=True)
        assert isinstance(data, list)
        return data

    def _verify_webhook_and_parse(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> tuple[str, dict[str, Any]] | None:
        secret = resolve_secret_env(self.webhook_secret_env, self._host_env)
        signature = _header_get(headers, "X-Hub-Signature-256").strip()
        if not signature.startswith("sha256="):
            raise ForgeWebhookAuthError("Missing or malformed X-Hub-Signature-256 header.")
        expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature.encode("utf-8"), expected.encode("utf-8")):
            raise ForgeWebhookAuthError("GitHub webhook signature verification failed.")

        event = _header_get(headers, "X-GitHub-Event").strip().lower()
        payload = parse_webhook_json(raw_body)
        repository = payload.get("repository")
        if not isinstance(repository, Mapping):
            return None
        full_name = repository.get("full_name")
        if not isinstance(full_name, str) or full_name.strip("/").lower() != f"{self.owner}/{self.repo}".lower():
            return None
        return event, payload

    def verify_and_parse_approval(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
        approval_label: str = "spec:approved",
        approval_command: str = "/approve-spec",
    ) -> ApprovalEvidence | None:
        """Verify X-Hub-Signature-256 (HMAC-SHA256), maintainer authorization, and Option 1 approval evidence."""
        parsed = self._verify_webhook_and_parse(headers=headers, raw_body=raw_body)
        if parsed is None:
            return None
        event, payload = parsed

        if event == "issue_comment" and payload.get("action") == "created":
            issue = payload.get("issue")
            comment = payload.get("comment")
            if (
                not isinstance(issue, Mapping)
                or not isinstance(issue.get("pull_request"), Mapping)
                or not isinstance(comment, Mapping)
            ):
                return None
            if str(issue.get("state", "")).lower() != "open":
                return None
            assoc = str(comment.get("author_association", "")).upper()
            if assoc not in _GITHUB_MAINTAINER_ASSOCIATIONS:
                return None
            body = comment.get("body")
            if not isinstance(body, str) or not has_unquoted_command_line(body, approval_command):
                return None
            user = comment.get("user")
            if not isinstance(user, Mapping) or str(user.get("type", "")).lower() == "bot":
                return None
            login = user.get("login")
            number = _valid_positive_int(issue.get("number"))
            if not isinstance(login, str) or not login or number is None or not self._is_approver_allowed(login):
                return None
            return ApprovalEvidence(forge="github", pr_number=number, approver=login, trigger="comment_command")

        if event == "pull_request" and payload.get("action") == "labeled":
            label = payload.get("label")
            pr = payload.get("pull_request")
            sender = payload.get("sender")
            if not isinstance(label, Mapping) or label.get("name") != approval_label:
                return None
            if not isinstance(pr, Mapping) or not isinstance(sender, Mapping):
                return None
            if str(pr.get("state", "")).lower() != "open":
                return None
            if str(sender.get("type", "")).lower() == "bot":
                return None
            number = _valid_positive_int(pr.get("number"))
            login = sender.get("login")
            head = pr.get("head")
            raw_sha = head.get("sha") if isinstance(head, Mapping) else None
            head_sha = raw_sha if isinstance(raw_sha, str) and raw_sha else None
            if not isinstance(login, str) or not login or number is None or not self._is_approver_allowed(login):
                return None
            return ApprovalEvidence(
                forge="github",
                pr_number=number,
                approver=login,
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
        """Verify X-Hub-Signature-256 and parse pull_request action=='closed' events (merged or closed)."""
        parsed = self._verify_webhook_and_parse(headers=headers, raw_body=raw_body)
        if parsed is None:
            return None
        event, payload = parsed
        if event != "pull_request" or payload.get("action") != "closed":
            return None
        pr = payload.get("pull_request")
        if not isinstance(pr, Mapping):
            return None
        number = _valid_positive_int(pr.get("number"))
        if number is None:
            return None
        head = pr.get("head")
        raw_branch = head.get("ref") if isinstance(head, Mapping) else None
        branch = raw_branch if isinstance(raw_branch, str) and raw_branch else None
        return PRClosedEvent(
            forge="github",
            pr_number=number,
            merged=pr.get("merged") is True,
            branch=branch,
        )

    def verify_and_parse_push(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> PushEvent | None:
        """Verify X-Hub-Signature-256 and parse GitHub branch push events (ignoring tags and deletions)."""
        parsed = self._verify_webhook_and_parse(headers=headers, raw_body=raw_body)
        if parsed is None:
            return None
        event, payload = parsed
        if event != "push" or payload.get("deleted") is True:
            return None
        ref = payload.get("ref")
        if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
            return None
        branch = ref[len("refs/heads/") :].strip()
        if not branch:
            return None
        raw_sha = payload.get("after")
        if not isinstance(raw_sha, str):
            return None
        commit_sha = raw_sha.strip().lower()
        if not _GIT_SHA_RE.fullmatch(commit_sha) or set(commit_sha) == {"0"}:
            return None
        repo_obj = payload.get("repository")
        full_name = repo_obj.get("full_name") if isinstance(repo_obj, Mapping) else None
        if not isinstance(full_name, str) or not full_name.strip("/"):
            return None
        return PushEvent(
            forge="github",
            repo_slug=full_name.strip("/").lower(),
            ref=ref,
            branch=branch,
            commit_sha=commit_sha,
        )

    async def get_pr_head_sha(self, pr_number: int) -> str:
        """Fetch the live head commit SHA of a GitHub pull request."""
        data = await self._request("GET", self._repo_path(f"/pulls/{pr_number}"))
        head = data.get("head")
        sha = head.get("sha") if isinstance(head, Mapping) else None
        if not isinstance(sha, str) or not sha:
            raise ForgeBrokerError(f"GitHub PR #{pr_number} response is missing head.sha.")
        return sha

    async def get_file_contents(self, ref: str, path: str) -> str:
        normalized = normalize_repo_file_path(path)
        encoded_path = quote(normalized, safe="/")
        data = await self._request("GET", self._repo_path(f"/contents/{encoded_path}"), params={"ref": ref})
        if data.get("encoding") != "base64":
            raise ForgeBrokerError(
                f"GitHub contents response for '{normalized}' has unsupported encoding '{data.get('encoding')}'."
            )
        encoded = data.get("content")
        if not isinstance(encoded, str):
            raise ForgeBrokerError(f"GitHub contents response for '{normalized}' is missing base64 content.")
        try:
            return base64.b64decode(encoded).decode("utf-8")
        except Exception:
            raise ForgeBrokerError(f"Failed to decode GitHub file content for '{normalized}'.") from None

    async def _commit_files(
        self,
        *,
        branch: str,
        parent_sha: str,
        commit_message: str,
        files: list[FileChange],
    ) -> str:
        encoded_parent = encode_ref_segment(parent_sha, label="commit SHA")
        encoded_branch = encode_ref_segment(branch, label="branch", safe="/")
        parent_commit = await self._request("GET", self._repo_path(f"/git/commits/{encoded_parent}"))
        base_tree_sha = str(parent_commit["tree"]["sha"])
        tree_entries: list[dict[str, Any]] = []
        for change in files:
            mode = "100755" if change.executable else "100644"
            if change.action == "delete":
                tree_entries.append({"path": change.path, "mode": mode, "type": "blob", "sha": None})
            else:
                blob = await self._request(
                    "POST",
                    self._repo_path("/git/blobs"),
                    json_body={"content": change.content, "encoding": "utf-8"},
                )
                tree_entries.append({"path": change.path, "mode": mode, "type": "blob", "sha": blob["sha"]})
        tree = await self._request(
            "POST",
            self._repo_path("/git/trees"),
            json_body={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        commit = await self._request(
            "POST",
            self._repo_path("/git/commits"),
            json_body={"message": commit_message, "tree": tree["sha"], "parents": [parent_sha]},
        )
        new_sha = str(commit["sha"])
        await self._request(
            "PATCH",
            self._repo_path(f"/git/refs/heads/{encoded_branch}"),
            json_body={"sha": new_sha, "force": False},
        )
        return new_sha

    async def _find_open_pr_for_branch(self, branch: str, base_branch: str) -> PullRequestRef | None:
        items = await self._request_list(
            "GET",
            self._repo_path("/pulls"),
            params={"head": f"{self.owner}:{branch}", "base": base_branch, "state": "open"},
        )
        for item in items:
            if not isinstance(item, Mapping):
                continue
            number = _valid_positive_int(item.get("number"))
            head = item.get("head")
            sha = head.get("sha") if isinstance(head, Mapping) else None
            url = item.get("html_url")
            if number is not None and isinstance(sha, str) and sha and isinstance(url, str) and url:
                return PullRequestRef(
                    forge="github",
                    owner=self.owner,
                    repo=self.repo,
                    number=number,
                    branch=branch,
                    head_sha=sha,
                    url=url,
                    draft=bool(item.get("draft", True)),
                )
        return None

    async def open_draft_pr(self, request: DraftSpecPRRequest) -> PullRequestRef:
        encoded_base = encode_ref_segment(request.base_branch, label="base branch", safe="/")
        encoded_branch = encode_ref_segment(request.branch, label="branch", safe="/")
        base_ref = await self._request("GET", self._repo_path(f"/git/ref/heads/{encoded_base}"))
        base_sha = str(base_ref["object"]["sha"])
        ref_resp, token = await self._request_raw(
            "POST",
            self._repo_path("/git/refs"),
            json_body={"ref": f"refs/heads/{request.branch}", "sha": base_sha},
        )
        if ref_resp.status_code == 422 and "already exists" in ref_resp.text.lower():
            existing = await self._find_open_pr_for_branch(request.branch, request.base_branch)
            if existing is not None:
                return existing
            existing_ref = await self._request("GET", self._repo_path(f"/git/ref/heads/{encoded_branch}"))
            existing_sha = str(existing_ref["object"]["sha"])
            if existing_sha == base_sha:
                head_sha = await self._commit_files(
                    branch=request.branch,
                    parent_sha=base_sha,
                    commit_message=request.commit_message,
                    files=request.files,
                )
            else:
                encoded_existing = encode_ref_segment(existing_sha, label="commit SHA")
                existing_commit = await self._request("GET", self._repo_path(f"/git/commits/{encoded_existing}"))
                if str(existing_commit.get("message", "")).strip() != request.commit_message.strip():
                    raise ForgeBrokerError(
                        f"GitHub branch '{request.branch}' already exists with unexpected commit {existing_sha}."
                    )
                head_sha = existing_sha
        else:
            self._decode_json_response(ref_resp, method="POST", token=token)
            head_sha = await self._commit_files(
                branch=request.branch,
                parent_sha=base_sha,
                commit_message=request.commit_message,
                files=request.files,
            )

        pr_resp, pr_token = await self._request_raw(
            "POST",
            self._repo_path("/pulls"),
            json_body={
                "title": request.title,
                "body": request.body,
                "head": request.branch,
                "base": request.base_branch,
                "draft": request.draft,
            },
        )
        if pr_resp.status_code == 422 and "already exists" in pr_resp.text.lower():
            existing = await self._find_open_pr_for_branch(request.branch, request.base_branch)
            if existing is not None:
                return existing
        pr_data = self._decode_json_response(pr_resp, method="POST", token=pr_token)
        return PullRequestRef(
            forge="github",
            owner=self.owner,
            repo=self.repo,
            number=int(pr_data["number"]),
            branch=request.branch,
            head_sha=head_sha,
            url=str(pr_data["html_url"]),
            draft=bool(pr_data.get("draft", request.draft)),
        )

    async def push_and_mark_ready(self, request: CodePushRequest) -> PullRequestRef:
        verify_matching_pr(request.pr, forge=self.forge, owner=self.owner, repo=self.repo)
        encoded_branch = encode_ref_segment(request.pr.branch, label="branch", safe="/")
        current_ref = await self._request("GET", self._repo_path(f"/git/ref/heads/{encoded_branch}"))
        live_sha = str(current_ref["object"]["sha"])
        if live_sha != request.expected_head_sha:
            raise ForgeBrokerError(
                f"Branch head moved ({live_sha} != expected {request.expected_head_sha}); aborting push."
            )
        new_sha = await self._commit_files(
            branch=request.pr.branch,
            parent_sha=live_sha,
            commit_message=request.commit_message,
            files=request.files,
        )
        pr_data = await self._request(
            "PATCH",
            self._repo_path(f"/pulls/{request.pr.number}"),
            json_body={"title": request.title},
        )
        draft = bool(pr_data.get("draft", request.pr.draft))
        if request.mark_ready and draft:
            node_id = pr_data.get("node_id")
            if not isinstance(node_id, str) or not node_id:
                raise ForgeBrokerError("GitHub PR response missing node_id required to mark ready for review.")
            gql_result = await self._request(
                "POST",
                _graphql_url_from_rest(self.api_base_url),
                json_body={
                    "query": (
                        "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
                        "{ pullRequest { isDraft } } }"
                    ),
                    "variables": {"id": node_id},
                },
            )
            if gql_result.get("errors"):
                raise ForgeBrokerError(f"GitHub GraphQL markPullRequestReadyForReview failed: {gql_result['errors']}")
            gql_data = gql_result.get("data")
            mutation_node = gql_data.get("markPullRequestReadyForReview") if isinstance(gql_data, Mapping) else None
            pr_node = mutation_node.get("pullRequest") if isinstance(mutation_node, Mapping) else None
            is_draft = pr_node.get("isDraft") if isinstance(pr_node, Mapping) else None
            if is_draft is not False:
                raise ForgeBrokerError("GitHub GraphQL did not confirm PR transitioned out of draft state.")
            draft = False
        return request.pr.model_copy(update={"head_sha": new_sha, "draft": draft})

    async def set_commit_status(self, report: CommitStatusReport) -> None:
        encoded_sha = encode_ref_segment(report.sha, label="commit SHA")
        body: dict[str, Any] = {
            "state": report.state,
            "context": report.context,
            "description": report.description,
        }
        if report.target_url:
            body["target_url"] = report.target_url
        await self._request("POST", self._repo_path(f"/statuses/{encoded_sha}"), json_body=body)

    async def merge_pr(
        self,
        pr: PullRequestRef,
        *,
        expected_sha: str,
        method: MergeMethod = "squash",
        delete_branch: bool = True,
    ) -> str:
        verify_matching_pr(pr, forge=self.forge, owner=self.owner, repo=self.repo)
        clean_sha = expected_sha.strip()
        if not clean_sha:
            raise ForgeBrokerError("expected_sha is required to guard against blind merges.")
        data = await self._request(
            "PUT",
            self._repo_path(f"/pulls/{pr.number}/merge"),
            json_body={"sha": clean_sha, "merge_method": method},
        )
        if not data.get("merged", False):
            raise ForgeBrokerError(f"GitHub declined merge for PR #{pr.number}: {data.get('message', 'unknown')}")
        if delete_branch:
            encoded_branch = encode_ref_segment(pr.branch, label="branch", safe="/")
            # Ignore 404/422 when GitHub already auto-deleted the head branch after merge.
            await self._request(
                "DELETE", self._repo_path(f"/git/refs/heads/{encoded_branch}"), allow_statuses=(404, 422)
            )
        return str(data.get("sha", ""))
