"""Shared ForgeBroker protocol and strict Pydantic models for GitHub and GitLab."""

from __future__ import annotations

import asyncio
import os
import posixpath
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal, Protocol
from urllib.parse import quote, urlparse

import httpx
import orjson
from pydantic import BaseModel, ConfigDict, Field, field_validator

ForgeStatusState = Literal["pending", "success", "failure", "error"]
MergeMethod = Literal["squash", "merge", "rebase"]
FileAction = Literal["create", "update", "delete"]
_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class ForgeBrokerError(RuntimeError):
    """Raised when a forge API operation fails or violates a safety guard."""


class ForgeConfigurationError(ForgeBrokerError):
    """Raised when required forge credentials or webhook secrets are missing or misconfigured."""


class ForgeWebhookAuthError(ForgeBrokerError):
    """Raised when an incoming forge webhook fails signature or token verification."""


def normalize_repo_file_path(raw_path: str) -> str:
    """Validate and normalize a repo-relative file path, rejecting traversal, NUL, dot segments, and empty segments."""
    if "\x00" in raw_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        raise ForgeBrokerError(f"Unsafe repository file path containing control character: '{raw_path}'")
    cleaned = raw_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or cleaned.endswith("/"):
        raise ForgeBrokerError(f"Unsafe or empty repository file path: '{raw_path}'")
    parts = cleaned.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ForgeBrokerError(f"Unsafe or non-canonical repository file path: '{raw_path}'")
    normalized = posixpath.normpath(cleaned)
    if normalized in ("", ".") or normalized.startswith(("../", "/")):
        raise ForgeBrokerError(f"Unsafe or empty repository file path: '{raw_path}'")
    return normalized


def encode_ref_segment(value: str, *, label: str = "ref", safe: str = "") -> str:
    """Validate and URL-encode a Git ref, branch, or SHA path segment."""
    cleaned = value.strip()
    if (
        not cleaned
        or "\x00" in cleaned
        or any(ch.isspace() for ch in cleaned)
        or ".." in cleaned.split("/")
        or cleaned.startswith("/")
        or cleaned.endswith("/")
    ):
        raise ForgeBrokerError(f"Unsafe or empty Git {label}: '{value}'")
    return quote(cleaned, safe=safe)


def verify_matching_pr(
    pr: PullRequestRef,
    *,
    forge: Literal["github", "gitlab"],
    owner: str,
    repo: str,
) -> None:
    """Ensure a PullRequestRef targets this broker's exact forge and repository."""
    if pr.forge != forge or pr.owner.strip("/").lower() != owner.lower() or pr.repo.strip("/").lower() != repo.lower():
        raise ForgeBrokerError(
            f"PullRequestRef {pr.forge}:{pr.owner}/{pr.repo}#{pr.number} does not match broker {forge}:{owner}/{repo}."
        )


def resolve_secret_env(env_var_name: str, host_env: Mapping[str, str] | None = None) -> str:
    """Look up and strip a required secret from host_env/os.environ, rejecting embedded CR/LF/NUL characters."""
    source = os.environ if host_env is None else host_env
    raw = source.get(env_var_name, "")
    stripped = raw.strip()
    if not stripped:
        raise ForgeConfigurationError(f"Required forge secret environment variable '{env_var_name}' is not set.")
    if "\r" in stripped or "\n" in stripped or "\x00" in stripped:
        raise ForgeConfigurationError(
            f"Forge secret environment variable '{env_var_name}' contains forbidden embedded control characters."
        )
    return stripped


def redact_secret(text: str, secret: str) -> str:
    """Scrub raw, stripped, repr-escaped, and URL-encoded forms of a credential value from error text."""
    if not secret:
        return text
    out = text
    candidates: list[str] = []
    for cand in (
        secret,
        secret.strip(),
        repr(secret)[1:-1],
        repr(secret.strip())[1:-1],
        quote(secret, safe=""),
        quote(secret.strip(), safe=""),
    ):
        if cand and cand not in candidates:
            candidates.append(cand)
    # Replace longest variants first so partial substrings don't leave trailing fragments.
    for cand in sorted(candidates, key=len, reverse=True):
        if cand in out:
            out = out.replace(cand, "[REDACTED]")
    return out


def has_unquoted_command_line(body: str, command: str) -> bool:
    """Return True if body contains an exact command line outside Markdown fenced or indented code blocks."""
    fence_char: str | None = None
    fence_len = 0
    for raw_line in body.split("\n"):
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        leading_spaces = len(line) - len(line.lstrip(" "))
        is_indented_code = line.startswith("\t") or leading_spaces >= 4
        stripped = line.strip()
        if fence_char is not None:
            if not is_indented_code and stripped.startswith(fence_char):
                run = len(stripped) - len(stripped.lstrip(fence_char))
                if run >= fence_len and stripped[run:] == "":
                    fence_char = None
                    fence_len = 0
            continue
        if is_indented_code:
            continue
        if stripped.startswith(("```", "~~~")):
            ch = stripped[0]
            run = len(stripped) - len(stripped.lstrip(ch))
            if ch == "~" or "`" not in stripped[run:]:
                fence_char = ch
                fence_len = run
                continue
        if stripped == command:
            return True
    return False


def encode_project_path(owner: str, repo: str) -> str:
    """URL-encode a forge owner/repo path segment (handles nested GitLab groups)."""
    return quote(f"{owner.strip('/')}/{repo.strip('/')}", safe="")


def parse_webhook_json(raw_body: bytes) -> dict[str, Any]:
    """Decode webhook payload JSON into a dict, failing closed on invalid JSON."""
    try:
        parsed = orjson.loads(raw_body)
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        raise ForgeBrokerError("Webhook body is not valid UTF-8 JSON.") from None
    if not isinstance(parsed, dict):
        raise ForgeBrokerError("Webhook JSON payload must be an object.")
    return parsed


def parse_retry_after_seconds(value: str | None) -> float | None:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) into a non-negative delay in seconds."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        seconds = float(stripped)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(stripped)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return max(0.0, (dt - datetime.now(tz=UTC)).total_seconds())


def is_retryable_response(response: httpx.Response) -> bool:
    """Return True for transient rate-limit (429, GitHub 403 rate limit) or 5xx responses."""
    if response.status_code in _RETRYABLE_STATUS_CODES:
        return True
    if response.status_code == 403:
        remaining = response.headers.get("X-RateLimit-Remaining")
        if remaining is not None and remaining.strip() == "0":
            return True
        if response.headers.get("Retry-After") is not None:
            return True
    return False


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    json_body: dict[str, Any] | None = None,
    params: dict[str, str] | None = None,
    secret: str,
    forge_label: str,
    max_retries: int = 3,
    retry_backoff_seconds: float = 0.5,
    max_retry_delay_seconds: float = 60.0,
) -> httpx.Response:
    """Execute an httpx request with exponential backoff and Retry-After handling for transient errors."""
    attempts = max(0, max_retries)
    for attempt in range(attempts + 1):
        try:
            response = await client.request(method, url, headers=headers, json=json_body, params=params)
        except httpx.TransportError as exc:
            if attempt < attempts:
                delay = min(max_retry_delay_seconds, max(0.0, retry_backoff_seconds * (2**attempt)))
                if delay > 0:
                    await asyncio.sleep(delay)
                continue
            raise ForgeBrokerError(redact_secret(f"{forge_label} API transport error: {exc}", secret)) from None
        except httpx.HTTPError as exc:
            raise ForgeBrokerError(redact_secret(f"{forge_label} API transport error: {exc}", secret)) from None

        if is_retryable_response(response) and attempt < attempts:
            retry_after = parse_retry_after_seconds(response.headers.get("Retry-After"))
            if retry_after is not None:
                delay = min(max_retry_delay_seconds, retry_after)
            else:
                delay = min(max_retry_delay_seconds, max(0.0, retry_backoff_seconds * (2**attempt)))
            if delay > 0:
                await asyncio.sleep(delay)
            continue
        return response
    raise ForgeBrokerError(f"{forge_label} API request exhausted retries.")  # pragma: no cover


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class FileChange(_StrictModel):
    """Single file mutation pushed atomically via a forge API."""

    path: str = Field(min_length=1)
    content: str = ""
    action: FileAction = "create"
    executable: bool = False

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return normalize_repo_file_path(value)


class PullRequestRef(_StrictModel):
    """Identifier and head SHA for an open PR (GitHub) or MR (GitLab)."""

    forge: Literal["github", "gitlab"]
    owner: str = Field(min_length=1)
    repo: str = Field(min_length=1)
    number: int = Field(ge=1)
    branch: str = Field(min_length=1)
    head_sha: str = Field(min_length=1)
    url: str = Field(min_length=1)
    draft: bool = True


class DraftSpecPRRequest(_StrictModel):
    """Stage 1 request opening a PR/MR (Draft by default) containing SpecDelta or direct-mode files."""

    branch: str = Field(min_length=1)
    base_branch: str = Field(default="main", min_length=1)
    title: str = Field(min_length=1)
    body: str = ""
    commit_message: str = Field(min_length=1)
    files: list[FileChange] = Field(min_length=1)
    draft: bool = True


class CodePushRequest(_StrictModel):
    """Stage 2 request pushing verified commits to an existing PR/MR branch and marking it ready."""

    pr: PullRequestRef
    expected_head_sha: str = Field(min_length=1)
    title: str = Field(min_length=1)
    commit_message: str = Field(min_length=1)
    files: list[FileChange] = Field(min_length=1)
    mark_ready: bool = True


class CommitStatusReport(_StrictModel):
    """Commit status report published to eidos/spec-approved or eidos/review."""

    sha: str = Field(min_length=1)
    context: str = Field(min_length=1)
    state: ForgeStatusState
    description: str = Field(default="", max_length=140)
    target_url: str | None = None

    @field_validator("target_url")
    @classmethod
    def _validate_target_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlparse(value)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise ValueError("target_url must use https:// or http:// with a hostname.")
        return value


class ApprovalEvidence(_StrictModel):
    """Verified Option 1 SpecDelta approval signal extracted from a webhook."""

    forge: Literal["github", "gitlab"]
    pr_number: int = Field(ge=1)
    approver: str = Field(min_length=1)
    trigger: Literal["comment_command", "label"]
    head_sha: str | None = None
    repo_slug: str | None = None


class PRClosedEvent(_StrictModel):
    """Verified webhook event indicating a PR/MR was closed or merged."""

    forge: Literal["github", "gitlab"]
    pr_number: int = Field(ge=1)
    merged: bool
    branch: str | None = None
    repo_slug: str | None = None


class PushEvent(_StrictModel):
    """Verified webhook event indicating a branch push carrying a non-deleted commit SHA."""

    forge: Literal["github", "gitlab"]
    repo_slug: str = Field(min_length=1)
    ref: str = Field(min_length=1)
    branch: str = Field(min_length=1)
    commit_sha: str = Field(min_length=1)


class ForgeBroker(Protocol):
    """Scoped broker holding forge credentials outside agent sandboxes."""

    @property
    def forge(self) -> Literal["github", "gitlab"]: ...

    def verify_and_parse_approval(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
        approval_label: str = "spec:approved",
        approval_command: str = "/approve-spec",
    ) -> ApprovalEvidence | None:
        """Authenticate webhook signature/token and return approval evidence if triggered."""
        ...

    def verify_and_parse_pr_closed(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> PRClosedEvent | None:
        """Authenticate webhook signature/token and return a PRClosedEvent when a PR/MR closes or merges."""
        ...

    def verify_and_parse_push(
        self,
        *,
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> PushEvent | None:
        """Authenticate webhook signature/token and return a PushEvent for branch pushes (ignoring tags/deletions)."""
        ...

    async def get_file_contents(self, ref: str, path: str) -> str:
        """Read a UTF-8 file from the remote repository at ref."""
        ...

    async def open_draft_pr(self, request: DraftSpecPRRequest) -> PullRequestRef:
        """Create a feature branch, commit Draft SpecDelta files, and open a Draft PR/MR."""
        ...

    async def push_and_mark_ready(self, request: CodePushRequest) -> PullRequestRef:
        """Atomically commit verified changes onto the PR/MR branch (SHA-guarded) and optionally mark ready."""
        ...

    async def set_commit_status(self, report: CommitStatusReport) -> None:
        """Publish a commit status check (e.g. eidos/spec-approved or eidos/review)."""
        ...

    async def merge_pr(
        self,
        pr: PullRequestRef,
        *,
        expected_sha: str,
        method: MergeMethod = "squash",
        delete_branch: bool = True,
    ) -> str:
        """Merge the PR/MR only if its current head SHA matches expected_sha; return merge commit SHA."""
        ...
