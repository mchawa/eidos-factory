"""Shared ForgeBroker protocol and strict Pydantic models for GitHub and GitLab."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any, Literal, Protocol
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, field_validator

ForgeStatusState = Literal["pending", "success", "failure", "error"]
MergeMethod = Literal["squash", "merge", "rebase"]
FileAction = Literal["create", "update", "delete"]


class ForgeBrokerError(RuntimeError):
    """Raised when a forge API operation fails or violates a safety guard."""


class ForgeWebhookAuthError(ForgeBrokerError):
    """Raised when an incoming forge webhook fails signature or token verification."""


def normalize_repo_file_path(raw_path: str) -> str:
    """Validate and normalize a repo-relative file path, rejecting traversal, NUL, and slashes."""
    if "\x00" in raw_path:
        raise ForgeBrokerError(f"Unsafe repository file path containing NUL byte: '{raw_path}'")
    cleaned = raw_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or cleaned.endswith("/") or ".." in cleaned.split("/"):
        raise ForgeBrokerError(f"Unsafe or empty repository file path: '{raw_path}'")
    return cleaned


def encode_ref_segment(value: str, *, label: str = "ref", safe: str = "") -> str:
    """Validate and URL-encode a Git ref, branch, or SHA path segment."""
    cleaned = value.strip()
    if not cleaned or "\x00" in cleaned or ".." in cleaned.split("/"):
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
    """Look up a required secret from host_env/os.environ without ever logging its value."""
    source = os.environ if host_env is None else host_env
    value = source.get(env_var_name, "")
    if not value or not value.strip():
        raise ForgeBrokerError(f"Required forge secret environment variable '{env_var_name}' is not set.")
    return value


def redact_secret(text: str, secret: str) -> str:
    """Scrub any accidental occurrence of a credential value from error text."""
    if secret and secret in text:
        return text.replace(secret, "[REDACTED]")
    return text


def encode_project_path(owner: str, repo: str) -> str:
    """URL-encode a forge owner/repo path segment (handles nested GitLab groups)."""
    return quote(f"{owner.strip('/')}/{repo.strip('/')}", safe="")


def parse_webhook_json(raw_body: bytes) -> dict[str, Any]:
    """Decode webhook payload JSON into a dict, failing closed on invalid JSON."""
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ForgeBrokerError("Webhook body is not valid UTF-8 JSON.") from exc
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
