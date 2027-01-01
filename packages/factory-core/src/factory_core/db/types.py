"""Typed domain records, constants, validation helpers, and errors shared across DB services (zero ORM imports)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast

ForgeKind = Literal["github", "gitlab", "bare_git"]
TriggerSource = Literal["webhook", "poll", "admin", "bulk"]
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
TokenRole = Literal["read", "admin"]
TokenScopeMode = Literal["all_repos", "selected_repos"]

VALID_FORGES: frozenset[str] = frozenset({"github", "gitlab", "bare_git"})
VALID_TRIGGER_SOURCES: frozenset[str] = frozenset({"webhook", "poll", "admin", "bulk"})
VALID_JOB_STATUSES: frozenset[str] = frozenset({"queued", "running", "succeeded", "failed", "cancelled"})
VALID_TOKEN_ROLES: frozenset[str] = frozenset({"read", "admin"})
VALID_TOKEN_SCOPE_MODES: frozenset[str] = frozenset({"all_repos", "selected_repos"})

# Negative int64 key so session-level poller/GC advisory locks never collide with positive repo_id locks.
POLLER_LEADER_LOCK_KEY: int = -4540740

_HEX_64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_MAX_ERROR_MESSAGE_LEN = 4000


class JobStateConflictError(RuntimeError):
    """Raised when an index job state transition (retry/cancel) conflicts with its current status."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime | None) -> datetime | None:
    """Normalize a datetime to timezone-aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def normalize_repo_slug(slug: str) -> str:
    """Normalize a repository slug to trimmed lowercase without outer slashes."""
    cleaned = slug.strip().strip("/").lower()
    if not cleaned:
        raise ValueError("Repository slug must not be empty.")
    return cleaned


def validate_forge(forge: str) -> ForgeKind:
    """Validate that forge is one of github, gitlab, or bare_git."""
    if forge not in VALID_FORGES:
        raise ValueError(f"Unsupported forge '{forge}'; expected one of {sorted(VALID_FORGES)}.")
    return cast(ForgeKind, forge)


def validate_trigger_source(trigger_source: str) -> TriggerSource:
    """Validate index_jobs trigger_source."""
    if trigger_source not in VALID_TRIGGER_SOURCES:
        raise ValueError(
            f"Unsupported trigger_source '{trigger_source}'; expected one of {sorted(VALID_TRIGGER_SOURCES)}."
        )
    return cast(TriggerSource, trigger_source)


def validate_job_status(status: str) -> JobStatus:
    """Validate index_jobs status."""
    if status not in VALID_JOB_STATUSES:
        raise ValueError(f"Unsupported job status '{status}'; expected one of {sorted(VALID_JOB_STATUSES)}.")
    return cast(JobStatus, status)


def validate_repo_bounds(
    *,
    history_depth: int | None = None,
    max_snapshots: int | None = None,
    poll_interval_seconds: int | None = None,
) -> None:
    """Validate optional per-repo override bounds matching DB CHECK constraints."""
    if history_depth is not None and not (1 <= history_depth <= 100_000):
        raise ValueError("history_depth must be between 1 and 100000.")
    if max_snapshots is not None and not (1 <= max_snapshots <= 100):
        raise ValueError("max_snapshots must be between 1 and 100.")
    if poll_interval_seconds is not None and not (0 <= poll_interval_seconds <= 86_400):
        raise ValueError("poll_interval_seconds must be between 0 and 86400.")


def validate_server_settings_bounds(
    *,
    default_history_depth: int | None = None,
    default_max_snapshots: int | None = None,
    default_poll_interval_seconds: int | None = None,
    default_rate_limit_rpm: int | None = None,
    presigned_ttl_seconds: int | None = None,
) -> None:
    """Validate server_settings bounds matching DB CHECK constraints."""
    if default_history_depth is not None and not (1 <= default_history_depth <= 100_000):
        raise ValueError("default_history_depth must be between 1 and 100000.")
    if default_max_snapshots is not None and not (1 <= default_max_snapshots <= 100):
        raise ValueError("default_max_snapshots must be between 1 and 100.")
    if default_poll_interval_seconds is not None and not (0 <= default_poll_interval_seconds <= 86_400):
        raise ValueError("default_poll_interval_seconds must be between 0 and 86400.")
    if default_rate_limit_rpm is not None and not (1 <= default_rate_limit_rpm <= 100_000):
        raise ValueError("default_rate_limit_rpm must be between 1 and 100000.")
    if presigned_ttl_seconds is not None and not (30 <= presigned_ttl_seconds <= 3600):
        raise ValueError("presigned_ttl_seconds must be between 30 and 3600.")


def validate_token_policy(
    *,
    role: str,
    scope_mode: str,
    token_hash: str,
    rate_limit_rpm: int | None = None,
) -> tuple[TokenRole, TokenScopeMode, str]:
    """Validate api_tokens role, scope_mode, SHA-256 hash, and rate_limit_rpm."""
    if role not in VALID_TOKEN_ROLES:
        raise ValueError(f"Unsupported token role '{role}'; expected 'read' or 'admin'.")
    if scope_mode not in VALID_TOKEN_SCOPE_MODES:
        raise ValueError(f"Unsupported scope_mode '{scope_mode}'; expected 'all_repos' or 'selected_repos'.")
    if role == "admin" and scope_mode != "all_repos":
        raise ValueError("Admin tokens must use scope_mode='all_repos'.")
    clean_hash = token_hash.strip().lower()
    if not _HEX_64_RE.fullmatch(clean_hash):
        raise ValueError("token_hash must be a 64-character lowercase SHA-256 hex digest.")
    if rate_limit_rpm is not None and not (1 <= rate_limit_rpm <= 100_000):
        raise ValueError("rate_limit_rpm must be between 1 and 100000.")
    return cast(TokenRole, role), cast(TokenScopeMode, scope_mode), clean_hash


def truncate_error_message(message: str) -> str:
    """Truncate error messages to fit bounded job storage."""
    if len(message) <= _MAX_ERROR_MESSAGE_LEN:
        return message
    return message[: _MAX_ERROR_MESSAGE_LEN - 3] + "..."


def _escape_ilike(pattern: str) -> str:
    return pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


@dataclass(frozen=True, slots=True)
class ServerSettingsRecord:
    """Immutable view of the singleton server_settings row."""

    id: int
    enable_embeddings: bool
    default_history_depth: int
    default_max_snapshots: int
    default_poll_interval_seconds: int
    public_api_url: str | None
    default_rate_limit_rpm: int
    presigned_redirect_enabled: bool
    presigned_ttl_seconds: int
    updated_at: datetime
    portal_enabled: bool = False


@dataclass(frozen=True, slots=True)
class RepoPollStateRecord:
    """Immutable view of worker-indexer's per-repository polling state (repo_poll_state table)."""

    repo_id: int
    last_polled_at: datetime | None = None
    last_remote_sha: str | None = None
    branch_heads: dict[str, str] = field(default_factory=dict)
    poll_failure_count: int = 0
    next_poll_at: datetime | None = None
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class RepoRecord:
    """Immutable view of a registered repository row (with optional joined poll-state fields)."""

    id: int
    forge: ForgeKind
    slug: str
    default_branch: str
    clone_url: str | None
    token_env: str | None
    webhook_secret_env: str | None
    enabled: bool
    index_enabled: bool
    history_depth: int | None
    max_snapshots: int | None
    poll_interval_seconds: int | None
    tracked_branches: tuple[str, ...] = ()
    last_polled_at: datetime | None = None
    last_remote_sha: str | None = None
    branch_heads: dict[str, str] = field(default_factory=dict)
    poll_failure_count: int = 0
    next_poll_at: datetime | None = None
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)
    portal_enabled: bool | None = None
    github_app_id: int | None = None
    github_app_installation_id: int | None = None
    github_app_private_key_env: str | None = None
    github_app_private_key_file: str | None = None

    def __post_init__(self) -> None:
        if not self.tracked_branches:
            object.__setattr__(self, "tracked_branches", (self.default_branch or "main",))


@dataclass(frozen=True, slots=True)
class RepoUpsertInput:
    """Input DTO for single or bulk repository upserts."""

    forge: ForgeKind
    slug: str
    default_branch: str = "main"
    tracked_branches: tuple[str, ...] | None = None
    clone_url: str | None = None
    token_env: str | None = None
    webhook_secret_env: str | None = None
    enabled: bool = True
    index_enabled: bool = True
    history_depth: int | None = None
    max_snapshots: int | None = None
    poll_interval_seconds: int | None = None
    portal_enabled: bool | None = None
    github_app_id: int | None = None
    github_app_installation_id: int | None = None
    github_app_private_key_env: str | None = None
    github_app_private_key_file: str | None = None


@dataclass(frozen=True, slots=True)
class SnapshotCreate:
    """Input DTO for committing an immutable snapshot artifact."""

    repo_id: int
    commit_sha: str
    branch: str
    schema_version: str
    embedding_schema_version: str
    uncompressed_sha256: str
    uncompressed_bytes: int
    zstd_object_key: str
    zstd_sha256: str
    zstd_bytes: int
    gzip_object_key: str
    gzip_sha256: str
    gzip_bytes: int
    has_embeddings: bool = False
    embedding_warning: str | None = None
    portal_prefix: str | None = None
    portal_built_at: datetime | None = None
    portal_warning: str | None = None
    build_duration_ms: int = 0
    built_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SnapshotRecord:
    """Immutable view of a published snapshot row."""

    id: int
    repo_id: int
    commit_sha: str
    branch: str
    schema_version: str
    embedding_schema_version: str
    uncompressed_sha256: str
    uncompressed_bytes: int
    zstd_object_key: str
    zstd_sha256: str
    zstd_bytes: int
    gzip_object_key: str
    gzip_sha256: str
    gzip_bytes: int
    has_embeddings: bool
    embedding_warning: str | None
    is_latest: bool
    built_at: datetime
    build_duration_ms: int
    portal_prefix: str | None = None
    portal_built_at: datetime | None = None
    portal_warning: str | None = None


@dataclass(frozen=True, slots=True)
class IndexJobRecord:
    """Immutable view of a PostgreSQL index_jobs row."""

    id: int
    repo_id: int
    requested_sha: str | None
    branch: str
    trigger_source: TriggerSource
    status: JobStatus
    priority: int
    attempts: int
    max_attempts: int
    run_after: datetime
    worker_id: str | None
    lease_expires_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    snapshot_id: int | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ApiTokenRecord:
    """Immutable view of an api_tokens row joined with its scoped repo_ids."""

    id: int
    name: str
    token_prefix: str
    token_hash: str
    role: TokenRole
    scope_mode: TokenScopeMode
    repo_ids: tuple[int, ...] = ()
    rate_limit_rpm: int | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    created_by: str = "admin"
    created_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class AuditEventRecord:
    """Immutable view of an audit_events row."""

    id: int
    actor: str
    action: str
    target_type: str
    target_id: str
    details: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class QueueStats:
    """Aggregated counts for /v1/admin/overview and Prometheus metrics."""

    repos_total: int
    repos_enabled: int
    snapshots_total: int
    active_tokens: int
    jobs_queued: int
    jobs_running: int
    jobs_succeeded: int
    jobs_failed: int
    jobs_cancelled: int


def _settings_model_to_record(model: Any) -> ServerSettingsRecord:
    return ServerSettingsRecord(
        id=int(_field(model, "id", 1)),
        enable_embeddings=bool(_field(model, "enable_embeddings", True)),
        default_history_depth=int(_field(model, "default_history_depth", 500)),
        default_max_snapshots=int(_field(model, "default_max_snapshots", 5)),
        default_poll_interval_seconds=int(_field(model, "default_poll_interval_seconds", 300)),
        public_api_url=_field(model, "public_api_url"),
        default_rate_limit_rpm=int(_field(model, "default_rate_limit_rpm", 120)),
        presigned_redirect_enabled=bool(_field(model, "presigned_redirect_enabled", False)),
        presigned_ttl_seconds=int(_field(model, "presigned_ttl_seconds", 300)),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
        portal_enabled=bool(_field(model, "portal_enabled", False)),
    )


def _normalize_branch_heads_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
            out[k.strip()] = v.strip().lower()
    return out


def _normalize_tracked_branches_tuple(raw: Any, default_branch: str) -> tuple[str, ...]:
    fallback = (default_branch,) if default_branch else ("main",)
    if not isinstance(raw, (list, tuple)):
        return fallback
    deduped: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                deduped.append(cleaned)
    return tuple(deduped) if deduped else fallback


def _poll_state_model_to_record(model: Any) -> RepoPollStateRecord:
    return RepoPollStateRecord(
        repo_id=int(_field(model, "repo_id")),
        last_polled_at=ensure_utc(_field(model, "last_polled_at")),
        last_remote_sha=_field(model, "last_remote_sha"),
        branch_heads=_normalize_branch_heads_map(_field(model, "branch_heads")),
        poll_failure_count=int(_field(model, "poll_failure_count", 0)),
        next_poll_at=ensure_utc(_field(model, "next_poll_at")),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
    )


def _repo_model_to_record(model: Any, *, poll_state: RepoPollStateRecord | None = None) -> RepoRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    default_branch = str(_field(model, "default_branch", "main")).strip() or "main"
    tracked_branches = _normalize_tracked_branches_tuple(_field(model, "tracked_branches"), default_branch)
    last_polled_at = (
        poll_state.last_polled_at if poll_state is not None else ensure_utc(_field(model, "last_polled_at"))
    )
    last_remote_sha = poll_state.last_remote_sha if poll_state is not None else _field(model, "last_remote_sha")
    branch_heads = (
        dict(poll_state.branch_heads)
        if poll_state is not None
        else _normalize_branch_heads_map(_field(model, "branch_heads"))
    )
    poll_failure_count = (
        poll_state.poll_failure_count if poll_state is not None else int(_field(model, "poll_failure_count", 0) or 0)
    )
    next_poll_at = poll_state.next_poll_at if poll_state is not None else ensure_utc(_field(model, "next_poll_at"))
    raw_portal_enabled = _field(model, "portal_enabled")
    return RepoRecord(
        id=int(raw_id),
        forge=cast(ForgeKind, _field(model, "forge")),
        slug=str(_field(model, "slug")),
        default_branch=default_branch,
        tracked_branches=tracked_branches,
        clone_url=_field(model, "clone_url"),
        token_env=_field(model, "token_env"),
        webhook_secret_env=_field(model, "webhook_secret_env"),
        enabled=bool(_field(model, "enabled", True)),
        index_enabled=bool(_field(model, "index_enabled", True)),
        history_depth=_field(model, "history_depth"),
        max_snapshots=_field(model, "max_snapshots"),
        poll_interval_seconds=_field(model, "poll_interval_seconds"),
        last_polled_at=last_polled_at,
        last_remote_sha=last_remote_sha,
        branch_heads=branch_heads,
        poll_failure_count=poll_failure_count,
        next_poll_at=next_poll_at,
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
        portal_enabled=None if raw_portal_enabled is None else bool(raw_portal_enabled),
        github_app_id=(int(_field(model, "github_app_id")) if _field(model, "github_app_id") is not None else None),
        github_app_installation_id=(
            int(_field(model, "github_app_installation_id"))
            if _field(model, "github_app_installation_id") is not None
            else None
        ),
        github_app_private_key_env=_field(model, "github_app_private_key_env"),
        github_app_private_key_file=_field(model, "github_app_private_key_file"),
    )


def _snapshot_model_to_record(model: Any) -> SnapshotRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    return SnapshotRecord(
        id=int(raw_id),
        repo_id=int(_field(model, "repo_id")),
        commit_sha=str(_field(model, "commit_sha")),
        branch=str(_field(model, "branch")),
        schema_version=str(_field(model, "schema_version")),
        embedding_schema_version=str(_field(model, "embedding_schema_version", "")),
        uncompressed_sha256=str(_field(model, "uncompressed_sha256")),
        uncompressed_bytes=int(_field(model, "uncompressed_bytes")),
        zstd_object_key=str(_field(model, "zstd_object_key")),
        zstd_sha256=str(_field(model, "zstd_sha256")),
        zstd_bytes=int(_field(model, "zstd_bytes")),
        gzip_object_key=str(_field(model, "gzip_object_key")),
        gzip_sha256=str(_field(model, "gzip_sha256")),
        gzip_bytes=int(_field(model, "gzip_bytes")),
        has_embeddings=bool(_field(model, "has_embeddings", False)),
        embedding_warning=_field(model, "embedding_warning"),
        is_latest=bool(_field(model, "is_latest", False)),
        built_at=ensure_utc(_field(model, "built_at")) or _utc_now(),
        build_duration_ms=int(_field(model, "build_duration_ms", 0)),
        portal_prefix=_field(model, "portal_prefix"),
        portal_built_at=ensure_utc(_field(model, "portal_built_at")),
        portal_warning=_field(model, "portal_warning"),
    )


def _job_model_to_record(model: Any) -> IndexJobRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    return IndexJobRecord(
        id=int(raw_id),
        repo_id=int(_field(model, "repo_id")),
        requested_sha=_field(model, "requested_sha"),
        branch=str(_field(model, "branch", "main")),
        trigger_source=cast(TriggerSource, _field(model, "trigger_source")),
        status=cast(JobStatus, _field(model, "status", "queued")),
        priority=int(_field(model, "priority", 100)),
        attempts=int(_field(model, "attempts", 0)),
        max_attempts=int(_field(model, "max_attempts", 3)),
        run_after=ensure_utc(_field(model, "run_after")) or _utc_now(),
        worker_id=_field(model, "worker_id"),
        lease_expires_at=ensure_utc(_field(model, "lease_expires_at")),
        started_at=ensure_utc(_field(model, "started_at")),
        finished_at=ensure_utc(_field(model, "finished_at")),
        snapshot_id=_field(model, "snapshot_id"),
        error_message=_field(model, "error_message"),
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
    )


def _token_model_to_record(model: Any, repo_ids: tuple[int, ...]) -> ApiTokenRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    return ApiTokenRecord(
        id=int(raw_id),
        name=str(_field(model, "name")),
        token_prefix=str(_field(model, "token_prefix")),
        token_hash=str(_field(model, "token_hash")),
        role=cast(TokenRole, _field(model, "role")),
        scope_mode=cast(TokenScopeMode, _field(model, "scope_mode", "all_repos")),
        repo_ids=tuple(sorted(set(repo_ids))),
        rate_limit_rpm=_field(model, "rate_limit_rpm"),
        expires_at=ensure_utc(_field(model, "expires_at")),
        revoked_at=ensure_utc(_field(model, "revoked_at")),
        last_used_at=ensure_utc(_field(model, "last_used_at")),
        created_by=str(_field(model, "created_by", "admin")),
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
    )


def _audit_model_to_record(model: Any) -> AuditEventRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    raw_details = _field(model, "details")
    return AuditEventRecord(
        id=int(raw_id),
        actor=str(_field(model, "actor")),
        action=str(_field(model, "action")),
        target_type=str(_field(model, "target_type")),
        target_id=str(_field(model, "target_id")),
        details=dict(raw_details) if isinstance(raw_details, Mapping) else {},
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
    )


__all__ = [
    "POLLER_LEADER_LOCK_KEY",
    "VALID_FORGES",
    "VALID_JOB_STATUSES",
    "VALID_TOKEN_ROLES",
    "VALID_TOKEN_SCOPE_MODES",
    "VALID_TRIGGER_SOURCES",
    "ApiTokenRecord",
    "AuditEventRecord",
    "ForgeKind",
    "IndexJobRecord",
    "JobStateConflictError",
    "JobStatus",
    "QueueStats",
    "RepoPollStateRecord",
    "RepoRecord",
    "RepoUpsertInput",
    "ServerSettingsRecord",
    "SnapshotCreate",
    "SnapshotRecord",
    "TokenRole",
    "TokenScopeMode",
    "TriggerSource",
    "ensure_utc",
    "normalize_repo_slug",
    "truncate_error_message",
    "validate_forge",
    "validate_job_status",
    "validate_repo_bounds",
    "validate_server_settings_bounds",
    "validate_token_policy",
    "validate_trigger_source",
]
