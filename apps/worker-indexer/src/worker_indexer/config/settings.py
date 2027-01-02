"""Typed Pydantic v2 environment configuration loader and defaults for worker-indexer."""

from __future__ import annotations

import math
import os
import secrets
import socket
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory_core.security import parse_allowed_secret_envs, parse_allowed_secret_file_dirs

DEFAULT_INDEXER_WORK_DIR = "/work"
DEFAULT_MAX_CONCURRENCY = 2
DEFAULT_MAX_MIRROR_DISK_MB = 4096
DEFAULT_LEASE_SECONDS = 300
DEFAULT_ORPHAN_GC_INTERVAL_SECONDS = 3600
MIN_ORPHAN_GC_AGE_SECONDS = 3600
DEFAULT_POLL_CONCURRENCY = 8
DEFAULT_POLL_TICK_SECONDS = 15.0
DEFAULT_MAX_MATCHED_BRANCHES_PER_REPO = 50
MAX_MATCHED_BRANCHES_PER_REPO_LIMIT = 500
DEFAULT_CLAIM_POLL_SECONDS = 1.0
DEFAULT_RECLAIM_INTERVAL_SECONDS = 30.0
DEFAULT_BUILD_TIMEOUT_SECONDS = 600
DEFAULT_PORTAL_BUILD_TIMEOUT_SECONDS = 120
DEFAULT_BASE_RETRY_BACKOFF_SECONDS = 30
DEFAULT_MAX_RETRY_BACKOFF_SECONDS = 3600
DEFAULT_DISCOVERY_TICK_SECONDS = 15.0
DEFAULT_DISCOVERY_CONCURRENCY = 4
DEFAULT_DISCOVERY_HTTP_TIMEOUT_SECONDS = 15.0
DEFAULT_DISCOVERY_MAX_PAGES = 100
DEFAULT_DISCOVERY_BASE_BACKOFF_SECONDS = 60
DEFAULT_DISCOVERY_MAX_BACKOFF_SECONDS = 3600
DEFAULT_SHUTDOWN_GRACE_SECONDS = 15.0


def _parse_bool(raw: str | None, *, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_int(
    raw: str | None,
    *,
    default: int,
    minimum: int,
    name: str,
    maximum: int | None = None,
) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}.") from exc
    if value < minimum:
        raise ValueError(f"Environment variable {name} must be >= {minimum}, got {value}.")
    if maximum is not None and value > maximum:
        raise ValueError(f"Environment variable {name} must be <= {maximum}, got {value}.")
    return value


def _parse_float(raw: str | None, *, default: float, minimum: float, name: str) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be a number, got {raw!r}.") from exc
    if not math.isfinite(value):
        raise ValueError(f"Environment variable {name} must be a finite number, got {raw!r}.")
    if value < minimum:
        raise ValueError(f"Environment variable {name} must be >= {minimum}, got {value}.")
    return value


def default_worker_id() -> str:
    """Generate a unique default worker identifier combining hostname, PID, and random hex."""
    host = socket.gethostname() or "worker"
    return f"{host}-{os.getpid()}-{secrets.token_hex(3)}"


class IndexerWorkerConfig(BaseModel):
    """Validated Pydantic v2 runtime configuration for worker-indexer loaded from environment variables."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    worker_id: str = Field(min_length=1)
    work_dir: Path
    max_concurrency: int = Field(default=DEFAULT_MAX_CONCURRENCY, ge=1)
    max_mirror_disk_mb: int = Field(default=DEFAULT_MAX_MIRROR_DISK_MB, ge=1)
    lease_seconds: int = Field(default=DEFAULT_LEASE_SECONDS, ge=10)
    orphan_gc_interval_seconds: int = Field(default=DEFAULT_ORPHAN_GC_INTERVAL_SECONDS, ge=0)
    orphan_min_age_seconds: int = Field(default=MIN_ORPHAN_GC_AGE_SECONDS, ge=0)
    poller_enabled: bool = True
    poll_concurrency: int = Field(default=DEFAULT_POLL_CONCURRENCY, ge=1)
    poll_tick_seconds: float = Field(default=DEFAULT_POLL_TICK_SECONDS, ge=0.1)
    max_matched_branches_per_repo: int = Field(
        default=DEFAULT_MAX_MATCHED_BRANCHES_PER_REPO,
        ge=1,
        le=MAX_MATCHED_BRANCHES_PER_REPO_LIMIT,
    )
    claim_poll_seconds: float = Field(default=DEFAULT_CLAIM_POLL_SECONDS, ge=0.05)
    reclaim_interval_seconds: float = Field(default=DEFAULT_RECLAIM_INTERVAL_SECONDS, ge=0.1)
    build_timeout_seconds: int = Field(default=DEFAULT_BUILD_TIMEOUT_SECONDS, ge=10)
    portal_build_timeout_seconds: int = Field(default=DEFAULT_PORTAL_BUILD_TIMEOUT_SECONDS, ge=5)
    base_retry_backoff_seconds: int = Field(default=DEFAULT_BASE_RETRY_BACKOFF_SECONDS, ge=0)
    max_retry_backoff_seconds: int = Field(default=DEFAULT_MAX_RETRY_BACKOFF_SECONDS, ge=1)
    discovery_enabled: bool = True
    discovery_tick_seconds: float = Field(default=DEFAULT_DISCOVERY_TICK_SECONDS, ge=0.1)
    discovery_concurrency: int = Field(default=DEFAULT_DISCOVERY_CONCURRENCY, ge=1)
    discovery_http_timeout_seconds: float = Field(default=DEFAULT_DISCOVERY_HTTP_TIMEOUT_SECONDS, ge=1.0)
    discovery_max_pages: int = Field(default=DEFAULT_DISCOVERY_MAX_PAGES, ge=1)
    discovery_base_backoff_seconds: int = Field(default=DEFAULT_DISCOVERY_BASE_BACKOFF_SECONDS, ge=1)
    discovery_max_backoff_seconds: int = Field(default=DEFAULT_DISCOVERY_MAX_BACKOFF_SECONDS, ge=1)
    shutdown_grace_seconds: float = Field(default=DEFAULT_SHUTDOWN_GRACE_SECONDS, ge=0.0)
    allow_private_clone_hosts: bool = False
    allow_loopback_clone_hosts: bool = False
    embed_service_url: str | None = None
    embed_internal_token: str | None = Field(default=None, repr=False)
    allowed_secret_envs: frozenset[str] | None = None
    allowed_secret_file_dirs: tuple[str, ...] | None = None
    eidos_binary: str = Field(default="eidos", min_length=1)

    @field_validator(
        "poll_tick_seconds",
        "claim_poll_seconds",
        "reclaim_interval_seconds",
        "discovery_tick_seconds",
        "discovery_http_timeout_seconds",
        "shutdown_grace_seconds",
    )
    @classmethod
    def _validate_finite_float(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Interval configuration must be a finite number.")
        return value


def load_worker_config_from_env(env: Mapping[str, str] | None = None) -> IndexerWorkerConfig:
    """Parse canonical worker-indexer environment variables into an IndexerWorkerConfig."""
    source = os.environ if env is None else env
    lease_seconds = _parse_int(
        source.get("INDEXER_LEASE_SECONDS"),
        default=DEFAULT_LEASE_SECONDS,
        minimum=10,
        name="INDEXER_LEASE_SECONDS",
    )
    raw_orphan_age = _parse_int(
        source.get("INDEXER_ORPHAN_MIN_AGE_SECONDS"),
        default=MIN_ORPHAN_GC_AGE_SECONDS,
        minimum=0,
        name="INDEXER_ORPHAN_MIN_AGE_SECONDS",
    )
    effective_orphan_age = max(raw_orphan_age, MIN_ORPHAN_GC_AGE_SECONDS, 2 * lease_seconds)
    worker_id = source.get("INDEXER_WORKER_ID", "").strip() or default_worker_id()
    work_dir = Path(source.get("INDEXER_WORK_DIR", "").strip() or DEFAULT_INDEXER_WORK_DIR)
    embed_service_url = source.get("EMBED_SERVICE_URL", "").strip() or None
    embed_internal_token = source.get("EMBED_INTERNAL_TOKEN", "").strip() or None
    allowed_secret_envs = parse_allowed_secret_envs(source.get("ALLOWED_SECRET_ENVS"))
    allowed_secret_file_dirs = parse_allowed_secret_file_dirs(source.get("ALLOWED_SECRET_FILE_DIRS"))
    eidos_binary = source.get("EIDOS_BINARY", "").strip() or "eidos"

    return IndexerWorkerConfig(
        worker_id=worker_id,
        work_dir=work_dir,
        max_concurrency=_parse_int(
            source.get("INDEXER_MAX_CONCURRENCY"),
            default=DEFAULT_MAX_CONCURRENCY,
            minimum=1,
            name="INDEXER_MAX_CONCURRENCY",
        ),
        max_mirror_disk_mb=_parse_int(
            source.get("INDEXER_MAX_MIRROR_DISK_MB"),
            default=DEFAULT_MAX_MIRROR_DISK_MB,
            minimum=1,
            name="INDEXER_MAX_MIRROR_DISK_MB",
        ),
        lease_seconds=lease_seconds,
        orphan_gc_interval_seconds=_parse_int(
            source.get("INDEXER_ORPHAN_GC_INTERVAL_SECONDS"),
            default=DEFAULT_ORPHAN_GC_INTERVAL_SECONDS,
            minimum=0,
            name="INDEXER_ORPHAN_GC_INTERVAL_SECONDS",
        ),
        orphan_min_age_seconds=effective_orphan_age,
        poller_enabled=_parse_bool(source.get("INDEXER_POLLER_ENABLED"), default=True),
        poll_concurrency=_parse_int(
            source.get("INDEXER_POLL_CONCURRENCY"),
            default=DEFAULT_POLL_CONCURRENCY,
            minimum=1,
            name="INDEXER_POLL_CONCURRENCY",
        ),
        poll_tick_seconds=_parse_float(
            source.get("INDEXER_POLL_TICK_SECONDS"),
            default=DEFAULT_POLL_TICK_SECONDS,
            minimum=0.1,
            name="INDEXER_POLL_TICK_SECONDS",
        ),
        max_matched_branches_per_repo=_parse_int(
            source.get("INDEXER_MAX_MATCHED_BRANCHES_PER_REPO"),
            default=DEFAULT_MAX_MATCHED_BRANCHES_PER_REPO,
            minimum=1,
            maximum=MAX_MATCHED_BRANCHES_PER_REPO_LIMIT,
            name="INDEXER_MAX_MATCHED_BRANCHES_PER_REPO",
        ),
        claim_poll_seconds=_parse_float(
            source.get("INDEXER_CLAIM_POLL_SECONDS"),
            default=DEFAULT_CLAIM_POLL_SECONDS,
            minimum=0.05,
            name="INDEXER_CLAIM_POLL_SECONDS",
        ),
        reclaim_interval_seconds=_parse_float(
            source.get("INDEXER_RECLAIM_INTERVAL_SECONDS"),
            default=DEFAULT_RECLAIM_INTERVAL_SECONDS,
            minimum=0.1,
            name="INDEXER_RECLAIM_INTERVAL_SECONDS",
        ),
        build_timeout_seconds=_parse_int(
            source.get("INDEXER_BUILD_TIMEOUT_SECONDS"),
            default=DEFAULT_BUILD_TIMEOUT_SECONDS,
            minimum=10,
            name="INDEXER_BUILD_TIMEOUT_SECONDS",
        ),
        portal_build_timeout_seconds=_parse_int(
            source.get("INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS"),
            default=DEFAULT_PORTAL_BUILD_TIMEOUT_SECONDS,
            minimum=5,
            name="INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS",
        ),
        base_retry_backoff_seconds=_parse_int(
            source.get("INDEXER_BASE_RETRY_BACKOFF_SECONDS"),
            default=DEFAULT_BASE_RETRY_BACKOFF_SECONDS,
            minimum=0,
            name="INDEXER_BASE_RETRY_BACKOFF_SECONDS",
        ),
        max_retry_backoff_seconds=_parse_int(
            source.get("INDEXER_MAX_RETRY_BACKOFF_SECONDS"),
            default=DEFAULT_MAX_RETRY_BACKOFF_SECONDS,
            minimum=1,
            name="INDEXER_MAX_RETRY_BACKOFF_SECONDS",
        ),
        discovery_enabled=_parse_bool(source.get("INDEXER_DISCOVERY_ENABLED"), default=True),
        discovery_tick_seconds=_parse_float(
            source.get("INDEXER_DISCOVERY_TICK_SECONDS"),
            default=DEFAULT_DISCOVERY_TICK_SECONDS,
            minimum=0.1,
            name="INDEXER_DISCOVERY_TICK_SECONDS",
        ),
        discovery_concurrency=_parse_int(
            source.get("INDEXER_DISCOVERY_CONCURRENCY"),
            default=DEFAULT_DISCOVERY_CONCURRENCY,
            minimum=1,
            name="INDEXER_DISCOVERY_CONCURRENCY",
        ),
        discovery_http_timeout_seconds=_parse_float(
            source.get("INDEXER_DISCOVERY_HTTP_TIMEOUT_SECONDS"),
            default=DEFAULT_DISCOVERY_HTTP_TIMEOUT_SECONDS,
            minimum=1.0,
            name="INDEXER_DISCOVERY_HTTP_TIMEOUT_SECONDS",
        ),
        discovery_max_pages=_parse_int(
            source.get("INDEXER_DISCOVERY_MAX_PAGES"),
            default=DEFAULT_DISCOVERY_MAX_PAGES,
            minimum=1,
            name="INDEXER_DISCOVERY_MAX_PAGES",
        ),
        discovery_base_backoff_seconds=_parse_int(
            source.get("INDEXER_DISCOVERY_BASE_BACKOFF_SECONDS"),
            default=DEFAULT_DISCOVERY_BASE_BACKOFF_SECONDS,
            minimum=1,
            name="INDEXER_DISCOVERY_BASE_BACKOFF_SECONDS",
        ),
        discovery_max_backoff_seconds=_parse_int(
            source.get("INDEXER_DISCOVERY_MAX_BACKOFF_SECONDS"),
            default=DEFAULT_DISCOVERY_MAX_BACKOFF_SECONDS,
            minimum=1,
            name="INDEXER_DISCOVERY_MAX_BACKOFF_SECONDS",
        ),
        shutdown_grace_seconds=_parse_float(
            source.get("INDEXER_SHUTDOWN_GRACE_SECONDS"),
            default=DEFAULT_SHUTDOWN_GRACE_SECONDS,
            minimum=0.0,
            name="INDEXER_SHUTDOWN_GRACE_SECONDS",
        ),
        allow_private_clone_hosts=_parse_bool(source.get("INDEXER_ALLOW_PRIVATE_CLONE_HOSTS"), default=False),
        allow_loopback_clone_hosts=_parse_bool(source.get("INDEXER_ALLOW_LOOPBACK_CLONE_HOSTS"), default=False),
        embed_service_url=embed_service_url,
        embed_internal_token=embed_internal_token,
        allowed_secret_envs=allowed_secret_envs,
        allowed_secret_file_dirs=allowed_secret_file_dirs,
        eidos_binary=eidos_binary,
    )


__all__ = [
    "DEFAULT_BASE_RETRY_BACKOFF_SECONDS",
    "DEFAULT_BUILD_TIMEOUT_SECONDS",
    "DEFAULT_CLAIM_POLL_SECONDS",
    "DEFAULT_DISCOVERY_BASE_BACKOFF_SECONDS",
    "DEFAULT_DISCOVERY_CONCURRENCY",
    "DEFAULT_DISCOVERY_HTTP_TIMEOUT_SECONDS",
    "DEFAULT_DISCOVERY_MAX_BACKOFF_SECONDS",
    "DEFAULT_DISCOVERY_MAX_PAGES",
    "DEFAULT_DISCOVERY_TICK_SECONDS",
    "DEFAULT_INDEXER_WORK_DIR",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_MAX_CONCURRENCY",
    "DEFAULT_MAX_MATCHED_BRANCHES_PER_REPO",
    "DEFAULT_MAX_MIRROR_DISK_MB",
    "DEFAULT_MAX_RETRY_BACKOFF_SECONDS",
    "DEFAULT_ORPHAN_GC_INTERVAL_SECONDS",
    "DEFAULT_POLL_CONCURRENCY",
    "DEFAULT_POLL_TICK_SECONDS",
    "DEFAULT_PORTAL_BUILD_TIMEOUT_SECONDS",
    "DEFAULT_RECLAIM_INTERVAL_SECONDS",
    "DEFAULT_SHUTDOWN_GRACE_SECONDS",
    "MAX_MATCHED_BRANCHES_PER_REPO_LIMIT",
    "MIN_ORPHAN_GC_AGE_SECONDS",
    "IndexerWorkerConfig",
    "default_worker_id",
    "load_worker_config_from_env",
]
