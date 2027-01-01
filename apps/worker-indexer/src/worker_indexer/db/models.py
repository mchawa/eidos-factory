"""Service-owned SQLModel tables for worker-indexer plus read-only Core table descriptors."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Text,
    UniqueConstraint,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import registry
from sqlmodel import Field, SQLModel

# Dedicated MetaData and mapper registry bound ONLY to worker-indexer's 3 owned tables (isolated from api-index).
WORKER_INDEXER_METADATA = MetaData()
_WORKER_INDEXER_REGISTRY = registry(metadata=WORKER_INDEXER_METADATA)


class WorkerIndexerSQLModel(SQLModel, registry=_WORKER_INDEXER_REGISTRY):
    """Base SQLModel binding worker-indexer tables strictly to WORKER_INDEXER_METADATA."""


class Snapshot(WorkerIndexerSQLModel, table=True):
    """Published immutable compressed Eidos SQLite snapshot metadata referencing object storage keys."""

    __tablename__ = "snapshots"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint(
            "repo_id",
            "branch",
            "commit_sha",
            "schema_version",
            "embedding_schema_version",
            name="snapshots_repo_branch_commit_schema_key",
        ),
        CheckConstraint(
            "uncompressed_bytes >= 0 AND zstd_bytes >= 0 AND gzip_bytes >= 0 AND build_duration_ms >= 0",
            name="snapshots_bytes_check",
        ),
        Index(
            "uq_snapshots_repo_branch_latest",
            "repo_id",
            "branch",
            unique=True,
            postgresql_where=text("is_latest = TRUE"),
        ),
        Index("idx_snapshots_repo_built_at", "repo_id", desc("built_at")),
        Index("idx_snapshots_repo_branch_built_at", "repo_id", "branch", desc("built_at")),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    repo_id: int = Field(sa_column=Column(BigInteger(), nullable=False))
    commit_sha: str = Field(sa_column=Column(Text(), nullable=False))
    branch: str = Field(sa_column=Column(Text(), nullable=False))
    schema_version: str = Field(sa_column=Column(Text(), nullable=False))
    embedding_schema_version: str = Field(
        default="", sa_column=Column(Text(), nullable=False, server_default=text("''"))
    )
    uncompressed_sha256: str = Field(sa_column=Column(Text(), nullable=False))
    uncompressed_bytes: int = Field(sa_column=Column(BigInteger(), nullable=False))
    zstd_object_key: str = Field(sa_column=Column(Text(), nullable=False))
    zstd_sha256: str = Field(sa_column=Column(Text(), nullable=False))
    zstd_bytes: int = Field(sa_column=Column(BigInteger(), nullable=False))
    gzip_object_key: str = Field(sa_column=Column(Text(), nullable=False))
    gzip_sha256: str = Field(sa_column=Column(Text(), nullable=False))
    gzip_bytes: int = Field(sa_column=Column(BigInteger(), nullable=False))
    has_embeddings: bool = Field(
        default=False, sa_column=Column(Boolean(), nullable=False, server_default=text("false"))
    )
    embedding_warning: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    portal_prefix: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    portal_built_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    portal_warning: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    is_latest: bool = Field(default=False, sa_column=Column(Boolean(), nullable=False, server_default=text("false")))
    built_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    build_duration_ms: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))


class IndexJob(WorkerIndexerSQLModel, table=True):
    """Durable PostgreSQL job queue entry for background Eidos snapshot builds."""

    __tablename__ = "index_jobs"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint(
            "trigger_source IN ('webhook', 'poll', 'admin', 'bulk')",
            name="index_jobs_trigger_source_check",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="index_jobs_status_check",
        ),
        CheckConstraint(
            "attempts >= 0 AND max_attempts >= 1 AND max_attempts <= 20",
            name="index_jobs_attempts_check",
        ),
        Index(
            "uq_index_jobs_repo_branch_queued",
            "repo_id",
            "branch",
            unique=True,
            postgresql_where=text("status = 'queued'"),
        ),
        Index(
            "uq_index_jobs_repo_running",
            "repo_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index("idx_index_jobs_claim", "status", "run_after", "priority", "id"),
        Index(
            "idx_index_jobs_lease",
            "status",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
        Index("idx_index_jobs_repo_created", "repo_id", desc("created_at")),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    repo_id: int = Field(sa_column=Column(BigInteger(), nullable=False))
    requested_sha: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    branch: str = Field(default="main", sa_column=Column(Text(), nullable=False, server_default=text("'main'")))
    trigger_source: str = Field(sa_column=Column(Text(), nullable=False))
    status: str = Field(default="queued", sa_column=Column(Text(), nullable=False, server_default=text("'queued'")))
    priority: int = Field(default=100, sa_column=Column(Integer(), nullable=False, server_default=text("100")))
    attempts: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))
    max_attempts: int = Field(default=3, sa_column=Column(Integer(), nullable=False, server_default=text("3")))
    run_after: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    worker_id: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    lease_expires_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    started_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    finished_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    snapshot_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("snapshots.id", ondelete="SET NULL"), nullable=True),
    )
    error_message: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class RepoPollState(WorkerIndexerSQLModel, table=True):
    """Worker-owned per-repository Git ls-remote polling schedule and failure backoff state."""

    __tablename__ = "repo_poll_state"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint("poll_failure_count >= 0", name="repo_poll_state_failure_count_check"),
        Index("idx_repo_poll_state_next_poll", "next_poll_at"),
    )

    repo_id: int = Field(sa_column=Column(BigInteger(), primary_key=True, autoincrement=False))
    last_polled_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    last_remote_sha: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    branch_heads: dict[str, str] = Field(
        default_factory=dict,
        sa_column=Column(JSONB(astext_type=Text()), nullable=False, server_default=text("'{}'::jsonb")),
    )
    poll_failure_count: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))
    next_poll_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


# Read-only Core table descriptors referencing api-index-owned tables OUTSIDE WORKER_INDEXER_METADATA.
REPOS_TABLE = sa.table(
    "repos",
    sa.column("id"),
    sa.column("forge"),
    sa.column("slug"),
    sa.column("default_branch"),
    sa.column("tracked_branches"),
    sa.column("clone_url"),
    sa.column("token_env"),
    sa.column("webhook_secret_env"),
    sa.column("enabled"),
    sa.column("index_enabled"),
    sa.column("portal_enabled"),
    sa.column("history_depth"),
    sa.column("max_snapshots"),
    sa.column("poll_interval_seconds"),
    sa.column("created_at"),
    sa.column("updated_at"),
    sa.column("github_app_id"),
    sa.column("github_app_installation_id"),
    sa.column("github_app_private_key_env"),
    sa.column("github_app_private_key_file"),
)

SERVER_SETTINGS_TABLE = sa.table(
    "server_settings",
    sa.column("id"),
    sa.column("enable_embeddings"),
    sa.column("default_history_depth"),
    sa.column("default_max_snapshots"),
    sa.column("default_poll_interval_seconds"),
    sa.column("public_api_url"),
    sa.column("default_rate_limit_rpm"),
    sa.column("presigned_redirect_enabled"),
    sa.column("presigned_ttl_seconds"),
    sa.column("portal_enabled"),
    sa.column("updated_at"),
)

API_TOKENS_TABLE = sa.table(
    "api_tokens",
    sa.column("id"),
    sa.column("revoked_at"),
    sa.column("expires_at"),
)


__all__ = [
    "API_TOKENS_TABLE",
    "REPOS_TABLE",
    "SERVER_SETTINGS_TABLE",
    "WORKER_INDEXER_METADATA",
    "IndexJob",
    "RepoPollState",
    "Snapshot",
    "WorkerIndexerSQLModel",
]
