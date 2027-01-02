"""GitHub and GitLab push webhook signature/token verifiers, delivery dedup cache, and payload parsers."""

from __future__ import annotations

import hashlib
import hmac
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

import orjson

from factory_core.security import validate_branch_name, validate_repo_slug

_GIT_SHA_RE = re.compile(r"\A[0-9a-f]{7,64}\Z")
_GITHUB_SIG_RE = re.compile(r"\Asha256=[0-9a-fA-F]{64}\Z")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

DEFAULT_WEBHOOK_DEDUP_MAX_ENTRIES = 4096
DEFAULT_WEBHOOK_DEDUP_TTL_SECONDS = 900.0
_MAX_DELIVERY_ID_LEN = 128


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


class WebhookDeliveryCache:
    """Bounded TTL deduplication cache for verified X-GitHub-Delivery / X-Gitlab-Event-UUID IDs."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_WEBHOOK_DEDUP_MAX_ENTRIES,
        ttl_seconds: float = DEFAULT_WEBHOOK_DEDUP_TTL_SECONDS,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1.")
        self._max_entries = max_entries
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._clock = monotonic_clock
        self._entries: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._lock = threading.Lock()

    def _evict_expired(self, now: float) -> None:
        while self._entries:
            oldest_key, oldest_ts = next(iter(self._entries.items()))
            if (now - oldest_ts) >= self._ttl_seconds:
                del self._entries[oldest_key]
            else:
                break

    def is_duplicate(
        self,
        forge: str,
        delivery_id: str,
        *,
        now_monotonic: float | None = None,
    ) -> bool:
        """Return True if (forge, delivery_id) was already recorded within ttl_seconds."""
        key = (forge, delivery_id)
        now = self._clock() if now_monotonic is None else now_monotonic
        with self._lock:
            self._evict_expired(now)
            seen_at = self._entries.get(key)
            if seen_at is None:
                return False
            if (now - seen_at) >= self._ttl_seconds:
                del self._entries[key]
                return False
            self._entries.move_to_end(key)
            return True

    def record(
        self,
        forge: str,
        delivery_id: str,
        *,
        now_monotonic: float | None = None,
    ) -> None:
        """Record a verified (forge, delivery_id) entry, bounding total entries to max_entries."""
        key = (forge, delivery_id)
        now = self._clock() if now_monotonic is None else now_monotonic
        with self._lock:
            self._evict_expired(now)
            self._entries[key] = now
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._entries)


def _header_get(headers: Mapping[str, str], name: str) -> str:
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return ""


def validate_webhook_auth_headers(
    forge: Literal["github", "gitlab"],
    headers: Mapping[str, str],
) -> None:
    """Validate incoming webhook auth header syntax BEFORE parsing JSON or querying PostgreSQL.

    Raises ``ForgeWebhookAuthError`` when GitHub ``X-Hub-Signature-256`` is missing/malformed
    (must match ``sha256=<64 hex>``) or GitLab ``X-Gitlab-Token`` is blank/malformed.
    """
    if forge == "github":
        signature = _header_get(headers, "X-Hub-Signature-256").strip()
        if not _GITHUB_SIG_RE.fullmatch(signature):
            raise ForgeWebhookAuthError("Missing or malformed X-Hub-Signature-256 header.")
        return
    supplied = _header_get(headers, "X-Gitlab-Token").strip()
    if not supplied or _CONTROL_CHARS_RE.search(supplied) is not None:
        raise ForgeWebhookAuthError("Missing or malformed X-Gitlab-Token header.")


def extract_webhook_delivery_id(
    forge: Literal["github", "gitlab"],
    headers: Mapping[str, str],
) -> str | None:
    """Extract a validated delivery ID from X-GitHub-Delivery or X-Gitlab-Event-UUID, or None."""
    header_name = "X-GitHub-Delivery" if forge == "github" else "X-Gitlab-Event-UUID"
    raw = _header_get(headers, header_name).strip()
    if not raw or len(raw) > _MAX_DELIVERY_ID_LEN:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return None
    return raw


def _parse_webhook_json(raw_body: bytes) -> dict[str, Any]:
    try:
        parsed = orjson.loads(raw_body)
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        raise ForgeWebhookError("Webhook body is not valid UTF-8 JSON.") from None
    if not isinstance(parsed, dict):
        raise ForgeWebhookError("Webhook JSON payload must be an object.")
    return parsed


def extract_unverified_repo_slug(forge: Literal["github", "gitlab"], raw_body: bytes) -> str | None:
    """Extract and validate a repo slug before signature verification purely for per-repo secret lookup.

    Rejects NUL bytes and invalid slug characters via ``validate_repo_slug()`` prior to any DB lookup.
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
    try:
        return validate_repo_slug(raw)
    except ValueError:
        return None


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
    if not _GITHUB_SIG_RE.fullmatch(signature):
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
    try:
        repo_slug = validate_repo_slug(full_name)
    except ValueError as exc:
        raise ForgeWebhookError(f"Invalid repository slug in GitHub webhook payload: {exc}") from None

    return PushEvent(
        forge="github",
        repo_slug=repo_slug,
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
    try:
        repo_slug = validate_repo_slug(path_with_ns)
    except ValueError as exc:
        raise ForgeWebhookError(f"Invalid repository slug in GitLab webhook payload: {exc}") from None

    return PushEvent(
        forge="gitlab",
        repo_slug=repo_slug,
        ref=ref,
        branch=branch,
        commit_sha=commit_sha,
    )


__all__ = [
    "DEFAULT_WEBHOOK_DEDUP_MAX_ENTRIES",
    "DEFAULT_WEBHOOK_DEDUP_TTL_SECONDS",
    "ForgeConfigurationError",
    "ForgeWebhookAuthError",
    "ForgeWebhookError",
    "PushEvent",
    "WebhookDeliveryCache",
    "extract_unverified_repo_slug",
    "extract_webhook_delivery_id",
    "validate_webhook_auth_headers",
    "verify_and_parse_github_push",
    "verify_and_parse_gitlab_push",
]
