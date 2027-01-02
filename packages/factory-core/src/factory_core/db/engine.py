"""Shared PostgreSQL 18 async engine, session factory, health probe, pure-SQL job coalescing, and row mappers."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

import orjson
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from factory_core.db.types import (
    ApiTokenRecord,
    AuditEventRecord,
    DiscoverySourceRecord,
    ForgeCredentialRecord,
    IndexJobRecord,
    RepoPollStateRecord,
    RepoRecord,
    ServerSettingsRecord,
    SnapshotRecord,
    TriggerSource,
    _audit_model_to_record,
    _discovery_source_model_to_record,
    _forge_credential_model_to_record,
    _job_model_to_record,
    _poll_state_model_to_record,
    _repo_model_to_record,
    _settings_model_to_record,
    _snapshot_model_to_record,
    _token_model_to_record,
    ensure_utc,
    validate_trigger_source,
)
from factory_core.security.guards import validate_branch_name

DEFAULT_DB_POOL_SIZE: int = 5
DEFAULT_DB_MAX_OVERFLOW: int = 10
DEFAULT_DB_POOL_RECYCLE: int = 1800
DEFAULT_PG_KEEPALIVE_CONNECT_ARGS: Mapping[str, int] = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 5,
}

_ENQUEUE_JOB_SQL_NOW = text(
    """
    INSERT INTO index_jobs (
        repo_id, requested_sha, branch, trigger_source, status,
        priority, attempts, max_attempts, run_after, created_at, updated_at
    )
    VALUES (
        :repo_id, :requested_sha, :branch, :trigger_source, 'queued',
        :priority, 0, :max_attempts, NOW(), NOW(), NOW()
    )
    ON CONFLICT (repo_id, branch) WHERE status = 'queued'
    DO UPDATE SET
        requested_sha = EXCLUDED.requested_sha,
        trigger_source = EXCLUDED.trigger_source,
        priority = LEAST(index_jobs.priority, EXCLUDED.priority),
        attempts = 0,
        max_attempts = EXCLUDED.max_attempts,
        run_after = LEAST(index_jobs.run_after, EXCLUDED.run_after),
        error_message = NULL,
        updated_at = NOW()
    RETURNING
        id, repo_id, requested_sha, branch, trigger_source, status,
        priority, attempts, max_attempts, run_after, worker_id,
        lease_expires_at, started_at, finished_at, snapshot_id,
        error_message, created_at, updated_at
    """
)

_ENQUEUE_JOB_SQL_WITH_RUN_AFTER = text(
    """
    INSERT INTO index_jobs (
        repo_id, requested_sha, branch, trigger_source, status,
        priority, attempts, max_attempts, run_after, created_at, updated_at
    )
    VALUES (
        :repo_id, :requested_sha, :branch, :trigger_source, 'queued',
        :priority, 0, :max_attempts, :run_after, NOW(), NOW()
    )
    ON CONFLICT (repo_id, branch) WHERE status = 'queued'
    DO UPDATE SET
        requested_sha = EXCLUDED.requested_sha,
        trigger_source = EXCLUDED.trigger_source,
        priority = LEAST(index_jobs.priority, EXCLUDED.priority),
        attempts = 0,
        max_attempts = EXCLUDED.max_attempts,
        run_after = LEAST(index_jobs.run_after, EXCLUDED.run_after),
        error_message = NULL,
        updated_at = NOW()
    RETURNING
        id, repo_id, requested_sha, branch, trigger_source, status,
        priority, attempts, max_attempts, run_after, worker_id,
        lease_expires_at, started_at, finished_at, snapshot_id,
        error_message, created_at, updated_at
    """
)


def normalize_psycopg_url(url: str) -> str:
    """Normalize a PostgreSQL DSN to SQLAlchemy's postgresql+psycopg:// (Psycopg v3) driver scheme."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("DATABASE_URL must not be empty.")
    if "://" not in cleaned:
        raise ValueError("DATABASE_URL must use a postgres://, postgresql://, or postgresql+psycopg:// scheme.")
    scheme, rest = cleaned.split("://", 1)
    scheme_lower = scheme.lower()
    if scheme_lower not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("DATABASE_URL must use a postgres://, postgresql://, or postgresql+psycopg:// scheme.")
    if not rest.strip():
        raise ValueError("DATABASE_URL must include a host or database target.")
    normalized = cleaned if scheme == "postgresql+psycopg" else f"postgresql+psycopg://{rest}"
    try:
        parsed = urlsplit(normalized)
        port = parsed.port
    except ValueError:
        raise ValueError("DATABASE_URL is not a valid PostgreSQL URL.") from None
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("DATABASE_URL port must be between 1 and 65535.")
    if parsed.netloc.count("@") > 1:
        raise ValueError("DATABASE_URL contains an unencoded '@' in userinfo; percent-encode '@' as '%40'.")
    if not parsed.hostname and not parsed.path.strip("/"):
        raise ValueError("DATABASE_URL must include a host or database target.")
    return normalized


def _orjson_dumps(value: Any) -> str:
    return orjson.dumps(value).decode("utf-8")


def _resolve_int_setting(
    value: int | None,
    *,
    env_var: str,
    default: int,
    min_value: int,
    max_value: int,
) -> int:
    if value is not None:
        if isinstance(value, bool) or not isinstance(value, int) or not (min_value <= value <= max_value):
            raise ValueError(f"{env_var} must be an integer between {min_value} and {max_value}.")
        return value
    raw = os.environ.get(env_var, "").strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ValueError(f"{env_var} must be an integer between {min_value} and {max_value}.") from exc
    if not (min_value <= parsed <= max_value):
        raise ValueError(f"{env_var} must be an integer between {min_value} and {max_value}.")
    return parsed


def create_postgres_engine(database_url: str, **kwargs: Any) -> AsyncEngine:
    """Create a SQLAlchemy AsyncEngine backed by Psycopg v3, libpq TCP keepalives, and orjson JSONB serialization."""
    normalized_url = normalize_psycopg_url(database_url)
    engine_kwargs: dict[str, Any] = dict(kwargs)
    if normalized_url.startswith(("postgresql+psycopg://", "postgresql://", "postgres://")):
        merged_connect_args: dict[str, Any] = dict(DEFAULT_PG_KEEPALIVE_CONNECT_ARGS)
        caller_connect_args = engine_kwargs.get("connect_args")
        if isinstance(caller_connect_args, Mapping):
            merged_connect_args.update(caller_connect_args)
        engine_kwargs["connect_args"] = merged_connect_args
    return create_async_engine(
        normalized_url,
        json_serializer=_orjson_dumps,
        json_deserializer=orjson.loads,
        **engine_kwargs,
    )


def create_async_db_engine(
    database_url: str,
    *,
    pool_size: int | None = None,
    max_overflow: int | None = None,
    pool_recycle: int | None = None,
    pool_pre_ping: bool = True,
    **kwargs: Any,
) -> AsyncEngine:
    """Create a pooled SQLAlchemy AsyncEngine using Psycopg v3, env-configurable pool sizing, and orjson JSONB serialization."""
    engine_kwargs: dict[str, Any] = dict(kwargs)
    if "poolclass" not in engine_kwargs:
        resolved_pool_size = _resolve_int_setting(
            pool_size,
            env_var="DB_POOL_SIZE",
            default=DEFAULT_DB_POOL_SIZE,
            min_value=1,
            max_value=100,
        )
        resolved_max_overflow = _resolve_int_setting(
            max_overflow,
            env_var="DB_MAX_OVERFLOW",
            default=DEFAULT_DB_MAX_OVERFLOW,
            min_value=0,
            max_value=200,
        )
        resolved_pool_recycle = _resolve_int_setting(
            pool_recycle,
            env_var="DB_POOL_RECYCLE",
            default=DEFAULT_DB_POOL_RECYCLE,
            min_value=-1,
            max_value=86_400,
        )
        engine_kwargs.setdefault("pool_size", resolved_pool_size)
        engine_kwargs.setdefault("max_overflow", resolved_max_overflow)
        engine_kwargs.setdefault("pool_recycle", resolved_pool_recycle)
        engine_kwargs.setdefault("pool_pre_ping", pool_pre_ping)
    return create_postgres_engine(database_url, **engine_kwargs)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an AsyncSession factory with expire_on_commit=False for service repositories."""
    return async_sessionmaker(engine, expire_on_commit=False)


async def check_db_health(engine: AsyncEngine, *, timeout_seconds: float = 2.0) -> bool:
    """Run a bounded ``SELECT 1`` health probe against PostgreSQL, returning False on timeout or DB error."""

    async def _probe() -> bool:
        async with engine.connect() as conn:
            res = await conn.execute(text("SELECT 1"))
            return res.scalar() == 1

    try:
        return await asyncio.wait_for(_probe(), timeout=max(0.05, timeout_seconds))
    except (SQLAlchemyError, OSError, TimeoutError):
        return False


def settings_to_record(model: Any) -> ServerSettingsRecord:
    """Convert a ServerSettings row or mapping to an immutable ServerSettingsRecord."""
    return _settings_model_to_record(model)


def poll_state_to_record(model: Any) -> RepoPollStateRecord:
    """Convert a RepoPollState row or mapping to an immutable RepoPollStateRecord."""
    return _poll_state_model_to_record(model)


def repo_to_record(model: Any, *, poll_state: RepoPollStateRecord | None = None) -> RepoRecord:
    """Convert a Repo row or mapping (plus optional RepoPollStateRecord) to an immutable RepoRecord."""
    return _repo_model_to_record(model, poll_state=poll_state)


def snapshot_to_record(model: Any) -> SnapshotRecord:
    """Convert a Snapshot row or mapping to an immutable SnapshotRecord."""
    return _snapshot_model_to_record(model)


def job_to_record(model: Any) -> IndexJobRecord:
    """Convert an IndexJob row or mapping to an immutable IndexJobRecord."""
    return _job_model_to_record(model)


def token_to_record(model: Any, repo_ids: Sequence[int] = ()) -> ApiTokenRecord:
    """Convert an ApiToken row or mapping and scoped repo IDs to an immutable ApiTokenRecord."""
    return _token_model_to_record(model, tuple(int(rid) for rid in repo_ids))


def audit_to_record(model: Any) -> AuditEventRecord:
    """Convert an AuditEvent row or mapping to an immutable AuditEventRecord."""
    return _audit_model_to_record(model)


def discovery_source_to_record(model: Any) -> DiscoverySourceRecord:
    """Convert a DiscoverySource row or mapping to an immutable DiscoverySourceRecord."""
    return _discovery_source_model_to_record(model)


def forge_credential_to_record(model: Any) -> ForgeCredentialRecord:
    """Convert a ForgeCredential row or mapping to an immutable ForgeCredentialRecord."""
    return _forge_credential_model_to_record(model)


async def enqueue_index_job_in_session(
    session: Any,
    *,
    repo_id: int,
    requested_sha: str | None = None,
    branch: str | None = None,
    trigger_source: TriggerSource = "admin",
    priority: int = 100,
    max_attempts: int = 3,
    run_after: datetime | None = None,
) -> IndexJobRecord:
    """Atomically enqueue or coalesce a queued build job using pure parameterized SQL (zero ORM table coupling).

    Uses ``pg_advisory_xact_lock(repo_id)`` + ``ON CONFLICT (repo_id, branch) WHERE status = 'queued' DO UPDATE``,
    resetting ``attempts = 0``, ``max_attempts = EXCLUDED.max_attempts``, and ``error_message = NULL``.
    """
    valid_source = validate_trigger_source(trigger_source)
    if isinstance(priority, bool) or not isinstance(priority, int) or not (0 <= priority <= 1000):
        raise ValueError("priority must be an integer between 0 and 1000.")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not (1 <= max_attempts <= 20):
        raise ValueError("max_attempts must be between 1 and 20.")
    cleaned_branch: str | None = None
    if branch is not None:
        if not isinstance(branch, str):
            raise ValueError("Branch name must be a string.")
        stripped_branch = branch.strip()
        if stripped_branch:
            cleaned_branch = validate_branch_name(stripped_branch)
    target_run_after = ensure_utc(run_after)

    await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": repo_id})
    repo_res = (
        await session.execute(text("SELECT default_branch FROM repos WHERE id = :repo_id"), {"repo_id": repo_id})
    ).scalar_one_or_none()
    if repo_res is None:
        raise KeyError(f"Repository {repo_id} not found.")
    default_branch = repo_res if isinstance(repo_res, str) else str(getattr(repo_res, "default_branch", "main"))
    target_branch = cleaned_branch if cleaned_branch is not None else validate_branch_name(default_branch)

    params: dict[str, Any] = {
        "repo_id": repo_id,
        "requested_sha": requested_sha,
        "branch": target_branch,
        "trigger_source": valid_source,
        "priority": priority,
        "max_attempts": max_attempts,
    }
    if target_run_after is not None:
        params["run_after"] = target_run_after
        result = await session.execute(_ENQUEUE_JOB_SQL_WITH_RUN_AFTER, params)
    else:
        result = await session.execute(_ENQUEUE_JOB_SQL_NOW, params)
    row = result.mappings().one() if hasattr(result, "mappings") else result.scalar_one()
    return job_to_record(row)


__all__ = [
    "DEFAULT_DB_MAX_OVERFLOW",
    "DEFAULT_DB_POOL_RECYCLE",
    "DEFAULT_DB_POOL_SIZE",
    "DEFAULT_PG_KEEPALIVE_CONNECT_ARGS",
    "audit_to_record",
    "check_db_health",
    "create_async_db_engine",
    "create_postgres_engine",
    "create_session_factory",
    "discovery_source_to_record",
    "enqueue_index_job_in_session",
    "forge_credential_to_record",
    "job_to_record",
    "normalize_psycopg_url",
    "poll_state_to_record",
    "repo_to_record",
    "settings_to_record",
    "snapshot_to_record",
    "token_to_record",
]
