"""GitHub and GitLab push webhook signature/token verifiers and payload parsers owned by api-index."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import orjson

from factory_core.security import validate_branch_name

_GIT_SHA_RE = re.compile(r"\A[0-9a-f]{7,64}\Z")


class ForgeWebhookError(RuntimeError):
    """Base error for malformed or invalid forge webhook payloads."""


class ForgeWebhookAuthError(ForgeWebhookError):
    """Raised when incoming GitHub HMAC-SHA256 signature or GitLab token verification fails."""


class ForgeConfigurationError(ForgeWebhookError):
    """Raised when required webhook secret configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class PushEvent:
    """Verified branch push webhook event carrying a non-deleted commit SHA."""

    forge: Literal["github", "gitlab"]
    repo_slug: str
    ref: str
    branch: str
    commit_sha: str


def _header_get(headers: Mapping[str, str], name: str) -> str:
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return ""


def _parse_webhook_json(raw_body: bytes) -> dict[str, Any]:
    try:
        parsed = orjson.loads(raw_body)
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        raise ForgeWebhookError("Webhook body is not valid UTF-8 JSON.") from None
    if not isinstance(parsed, dict):
        raise ForgeWebhookError("Webhook JSON payload must be an object.")
    return parsed


def extract_unverified_repo_slug(forge: Literal["github", "gitlab"], raw_body: bytes) -> str | None:
    """Extract normalized repo slug before signature verification purely for per-repo secret lookup.

    Callers MUST NOT trust the returned value until ``verify_and_parse_*_push`` succeeds.
    """
    try:
        payload = _parse_webhook_json(raw_body)
    except ForgeWebhookError:
        return None
    if forge == "github":
        repo_obj = payload.get("repository")
        raw = repo_obj.get("full_name") if isinstance(repo_obj, Mapping) else None
    else:
        proj_obj = payload.get("project")
        raw = proj_obj.get("path_with_namespace") if isinstance(proj_obj, Mapping) else None
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().strip("/").lower()
    return cleaned or None


def verify_and_parse_github_push(
    *,
    headers: Mapping[str, str],
    raw_body: bytes,
    secret: str,
) -> PushEvent | None:
    """Verify GitHub X-Hub-Signature-256 (HMAC-SHA256) and parse branch push events (ignoring tags/deletions)."""
    clean_secret = secret.strip()
    if not clean_secret:
        raise ForgeConfigurationError("GitHub webhook secret must not be empty.")
    signature = _header_get(headers, "X-Hub-Signature-256").strip()
    if not signature.startswith("sha256="):
        raise ForgeWebhookAuthError("Missing or malformed X-Hub-Signature-256 header.")
    expected = "sha256=" + hmac.new(clean_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.encode("utf-8"), expected.encode("utf-8")):
        raise ForgeWebhookAuthError("GitHub webhook signature verification failed.")

    event = _header_get(headers, "X-GitHub-Event").strip().lower()
    payload = _parse_webhook_json(raw_body)
    if event != "push" or payload.get("deleted") is True:
        return None

    ref = payload.get("ref")
    if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
        return None
    raw_branch = ref[len("refs/heads/") :].strip()
    try:
        branch = validate_branch_name(raw_branch)
    except ValueError:
        return None

    raw_sha = payload.get("after")
    if not isinstance(raw_sha, str):
        return None
    commit_sha = raw_sha.strip().lower()
    if not _GIT_SHA_RE.fullmatch(commit_sha) or set(commit_sha) == {"0"}:
        return None

    repo_obj = payload.get("repository")
    full_name = repo_obj.get("full_name") if isinstance(repo_obj, Mapping) else None
    if not isinstance(full_name, str) or not full_name.strip().strip("/"):
        return None

    return PushEvent(
        forge="github",
        repo_slug=full_name.strip().strip("/").lower(),
        ref=ref,
        branch=branch,
        commit_sha=commit_sha,
    )


def verify_and_parse_gitlab_push(
    *,
    headers: Mapping[str, str],
    raw_body: bytes,
    token: str,
) -> PushEvent | None:
    """Verify GitLab X-Gitlab-Token in constant time and parse Push Hook branch events (ignoring tags/deletions)."""
    clean_token = token.strip()
    if not clean_token:
        raise ForgeConfigurationError("GitLab webhook token must not be empty.")
    supplied = _header_get(headers, "X-Gitlab-Token").strip()
    if not supplied or not hmac.compare_digest(supplied.encode("utf-8"), clean_token.encode("utf-8")):
        raise ForgeWebhookAuthError("GitLab webhook token verification failed.")

    payload = _parse_webhook_json(raw_body)
    if payload.get("object_kind") != "push":
        return None
    if _header_get(headers, "X-Gitlab-Event").strip().lower() != "push hook":
        return None

    ref = payload.get("ref")
    if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
        return None
    raw_branch = ref[len("refs/heads/") :].strip()
    try:
        branch = validate_branch_name(raw_branch)
    except ValueError:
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
    if not isinstance(path_with_ns, str) or not path_with_ns.strip().strip("/"):
        return None

    return PushEvent(
        forge="gitlab",
        repo_slug=path_with_ns.strip().strip("/").lower(),
        ref=ref,
        branch=branch,
        commit_sha=commit_sha,
    )


__all__ = [
    "ForgeConfigurationError",
    "ForgeWebhookAuthError",
    "ForgeWebhookError",
    "PushEvent",
    "extract_unverified_repo_slug",
    "verify_and_parse_github_push",
    "verify_and_parse_gitlab_push",
]
