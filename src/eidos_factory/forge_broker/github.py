"""GitHub REST v3 / GraphQL Forge Broker implementation."""

from __future__ import annotations

import base64
import hashlib
import hmac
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
    encode_ref_segment,
    has_unquoted_command_line,
    normalize_repo_file_path,
    parse_webhook_json,
    redact_secret,
    resolve_secret_env,
    verify_matching_pr,
)

DEFAULT_GITHUB_API_URL = "https://api.github.com"
_GITHUB_MAINTAINER_ASSOCIATIONS: frozenset[str] = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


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
    ) -> None:
        self.owner = owner.strip("/")
        self.repo = repo.strip("/")
        self.token_env = token_env
        self.webhook_secret_env = webhook_secret_env
        self.api_base_url = api_base_url.rstrip("/")
        self._http_client = http_client
        self._host_env = host_env
        self._allowed_approvers: frozenset[str] = frozenset(
            a.strip().lower() for a in (allowed_approvers or ()) if a.strip()
        )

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

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        allow_statuses: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        token = resolve_secret_env(self.token_env, self._host_env)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        try:
            if self._http_client is not None:
                response = await self._http_client.request(method, url, headers=headers, json=json_body, params=params)
            else:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    response = await client.request(method, url, headers=headers, json=json_body, params=params)
        except httpx.HTTPError as exc:
            raise ForgeBrokerError(redact_secret(f"GitHub API transport error: {exc}", token)) from None

        if response.status_code in allow_statuses:
            return {}
        if response.status_code >= 400:
            # Redact the full response body before truncating so a token spanning offset 300 cannot leak.
            detail = redact_secret(response.text, token)[:300]
            raise ForgeBrokerError(f"GitHub API {method} failed with HTTP {response.status_code}: {detail}")
        if not response.content:
            return {}
        try:
            data = response.json()
        except ValueError:
            raise ForgeBrokerError("GitHub API returned invalid JSON.") from None
        if not isinstance(data, dict):
            raise ForgeBrokerError("Unexpected non-object response from GitHub API.")
        return data

    def verify_and_parse_approval(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
        approval_label: str = "spec:approved",
        approval_command: str = "/approve-spec",
    ) -> ApprovalEvidence | None:
        """Verify X-Hub-Signature-256 (HMAC-SHA256), maintainer authorization, and Option 1 approval evidence."""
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

    async def open_draft_pr(self, request: DraftSpecPRRequest) -> PullRequestRef:
        encoded_base = encode_ref_segment(request.base_branch, label="base branch", safe="/")
        encode_ref_segment(request.branch, label="branch", safe="/")
        base_ref = await self._request("GET", self._repo_path(f"/git/ref/heads/{encoded_base}"))
        base_sha = str(base_ref["object"]["sha"])
        await self._request(
            "POST",
            self._repo_path("/git/refs"),
            json_body={"ref": f"refs/heads/{request.branch}", "sha": base_sha},
        )
        head_sha = await self._commit_files(
            branch=request.branch,
            parent_sha=base_sha,
            commit_message=request.commit_message,
            files=request.files,
        )
        pr_data = await self._request(
            "POST",
            self._repo_path("/pulls"),
            json_body={
                "title": request.title,
                "body": request.body,
                "head": request.branch,
                "base": request.base_branch,
                "draft": True,
            },
        )
        return PullRequestRef(
            forge="github",
            owner=self.owner,
            repo=self.repo,
            number=int(pr_data["number"]),
            branch=request.branch,
            head_sha=head_sha,
            url=str(pr_data["html_url"]),
            draft=bool(pr_data.get("draft", True)),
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
