"""Shared ForgeBroker protocol and strict Pydantic models for GitHub and GitLab."""

from __future__ import annotations

import os
import posixpath
from collections.abc import Mapping
from typing import Any, Literal, Protocol
from urllib.parse import quote, urlparse

import orjson
from pydantic import BaseModel, ConfigDict, Field, field_validator

ForgeStatusState = Literal["pending", "success", "failure", "error"]
MergeMethod = Literal["squash", "merge", "rebase"]
FileAction = Literal["create", "update", "delete"]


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
    """Stage 1 request opening a Draft PR/MR containing only a DLT-* SpecDelta."""

    branch: str = Field(min_length=1)
    base_branch: str = Field(default="main", min_length=1)
    title: str = Field(min_length=1)
    body: str = ""
    commit_message: str = Field(min_length=1)
    files: list[FileChange] = Field(min_length=1)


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
