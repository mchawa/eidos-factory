"""Service-owned SQLModel tables for api-index plus metadata-free SQLAlchemy Core refs for worker-indexer tables."""

from __future__ import annotations

from datetime import datetime
from typing import Any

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
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import registry
from sqlmodel import Field, SQLModel

API_INDEX_METADATA = MetaData()
_API_INDEX_REGISTRY = registry(metadata=API_INDEX_METADATA)


class ApiIndexSQLModel(SQLModel, registry=_API_INDEX_REGISTRY):
    """Base SQLModel bound exclusively to API_INDEX_METADATA (isolated from worker-indexer)."""


class ServerSettings(ApiIndexSQLModel, table=True):
    """Singleton server-wide indexing, rate-limit, and presigned redirect defaults."""

    __tablename__ = "server_settings"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint("id = 1", name="server_settings_id_check"),
        CheckConstraint(
            "default_history_depth >= 1 AND default_history_depth <= 100000",
            name="server_settings_default_history_depth_check",
        ),
        CheckConstraint(
            "default_max_snapshots >= 1 AND default_max_snapshots <= 100",
            name="server_settings_default_max_snapshots_check",
        ),
        CheckConstraint(
            "default_poll_interval_seconds >= 0 AND default_poll_interval_seconds <= 86400",
            name="server_settings_default_poll_interval_seconds_check",
        ),
        CheckConstraint(
            "default_rate_limit_rpm >= 1 AND default_rate_limit_rpm <= 100000",
            name="server_settings_default_rate_limit_rpm_check",
        ),
        CheckConstraint(
            "presigned_ttl_seconds >= 30 AND presigned_ttl_seconds <= 3600",
            name="server_settings_presigned_ttl_seconds_check",
        ),
    )

    id: int = Field(
        default=1,
        sa_column=Column(Integer(), primary_key=True, autoincrement=False, server_default=text("1")),
    )
    enable_embeddings: bool = Field(
        default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true"))
    )
    default_history_depth: int = Field(
        default=500, sa_column=Column(Integer(), nullable=False, server_default=text("500"))
    )
    default_max_snapshots: int = Field(default=5, sa_column=Column(Integer(), nullable=False, server_default=text("5")))
    default_poll_interval_seconds: int = Field(
        default=300, sa_column=Column(Integer(), nullable=False, server_default=text("300"))
    )
    public_api_url: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    default_rate_limit_rpm: int = Field(
        default=120, sa_column=Column(Integer(), nullable=False, server_default=text("120"))
    )
    presigned_redirect_enabled: bool = Field(
        default=False, sa_column=Column(Boolean(), nullable=False, server_default=text("false"))
    )
    presigned_ttl_seconds: int = Field(
        default=300, sa_column=Column(Integer(), nullable=False, server_default=text("300"))
    )
    portal_enabled: bool = Field(
        default=False, sa_column=Column(Boolean(), nullable=False, server_default=text("false"))
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class ForgeCredential(ApiIndexSQLModel, table=True):
    """Reusable non-secret GitHub/GitLab PAT env-var or GitHub App credential profile."""

    __tablename__ = "forge_credentials"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("name", name="forge_credentials_name_key"),
        CheckConstraint("btrim(name) <> ''", name="forge_credentials_name_check"),
        CheckConstraint("forge IN ('github', 'gitlab')", name="forge_credentials_forge_check"),
        CheckConstraint("auth_kind IN ('pat', 'github_app')", name="forge_credentials_auth_kind_check"),
        CheckConstraint(
            "github_app_id IS NULL OR github_app_id >= 1",
            name="forge_credentials_github_app_id_check",
        ),
        CheckConstraint(
            "github_app_installation_id IS NULL OR github_app_installation_id >= 1",
            name="forge_credentials_github_app_installation_id_check",
        ),
        CheckConstraint(
            "(auth_kind = 'pat' "
            "AND token_env IS NOT NULL AND btrim(token_env) <> '' "
            "AND github_app_id IS NULL "
            "AND github_app_installation_id IS NULL "
            "AND github_app_private_key_env IS NULL "
            "AND github_app_private_key_file IS NULL) "
            "OR (auth_kind = 'github_app' "
            "AND forge = 'github' "
            "AND token_env IS NULL "
            "AND github_app_id IS NOT NULL "
            "AND github_app_installation_id IS NOT NULL "
            "AND ((github_app_private_key_env IS NOT NULL AND btrim(github_app_private_key_env) <> '' "
            "AND github_app_private_key_file IS NULL) "
            "OR (github_app_private_key_file IS NOT NULL AND btrim(github_app_private_key_file) <> '' "
            "AND github_app_private_key_env IS NULL)))",
            name="forge_credentials_config_check",
        ),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    name: str = Field(sa_column=Column(Text(), nullable=False))
    forge: str = Field(sa_column=Column(Text(), nullable=False))
    auth_kind: str = Field(sa_column=Column(Text(), nullable=False))
    api_base_url: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    token_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    github_app_id: int | None = Field(default=None, sa_column=Column(BigInteger(), nullable=True))
    github_app_installation_id: int | None = Field(default=None, sa_column=Column(BigInteger(), nullable=True))
    github_app_private_key_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    github_app_private_key_file: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class DiscoverySource(ApiIndexSQLModel, table=True):
    """GitHub Organization or GitLab Group auto-discovery configuration and sync status."""

    __tablename__ = "discovery_sources"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("forge", "org_or_group", name="discovery_sources_forge_org_key"),
        CheckConstraint("forge IN ('github', 'gitlab')", name="discovery_sources_forge_check"),
        CheckConstraint(
            "sync_interval_seconds = 0 OR (sync_interval_seconds >= 60 AND sync_interval_seconds <= 86400)",
            name="discovery_sources_sync_interval_check",
        ),
        CheckConstraint(
            "last_discovered_count >= 0 AND last_registered_count >= 0 AND last_disabled_count >= 0 "
            "AND sync_failure_count >= 0",
            name="discovery_sources_counts_check",
        ),
        CheckConstraint(
            "credential_profile_id IS NULL OR token_env IS NULL",
            name="discovery_sources_credential_profile_exclusivity_check",
        ),
        Index("idx_discovery_sources_next_sync", "enabled", "next_sync_at"),
        Index("idx_discovery_sources_credential_profile_id", "credential_profile_id"),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    forge: str = Field(sa_column=Column(Text(), nullable=False))
    org_or_group: str = Field(sa_column=Column(Text(), nullable=False))
    api_base_url: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    token_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    credential_profile_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("forge_credentials.id", ondelete="RESTRICT"), nullable=True),
    )
    webhook_token_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    webhook_secret_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    require_eidos_dir: bool = Field(
        default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true"))
    )
    topic_filter: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB(astext_type=Text()), nullable=False, server_default=text("'[]'::jsonb")),
    )
    include_regex: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    exclude_regex: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    default_index_enabled: bool = Field(
        default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true"))
    )
    auto_provision_webhook: bool = Field(
        default=False, sa_column=Column(Boolean(), nullable=False, server_default=text("false"))
    )
    sync_interval_seconds: int = Field(
        default=3600, sa_column=Column(Integer(), nullable=False, server_default=text("3600"))
    )
    enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    last_synced_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    last_error: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    last_discovered_count: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))
    last_registered_count: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))
    last_disabled_count: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))
    sync_requested_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    next_sync_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    sync_failure_count: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class Repo(ApiIndexSQLModel, table=True):
    """Registered Git repository configuration owned by api-index (poll telemetry lives in worker-indexer)."""

    __tablename__ = "repos"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("forge", "slug", name="repos_forge_slug_key"),
        CheckConstraint("forge IN ('github', 'gitlab', 'bare_git')", name="repos_forge_check"),
        CheckConstraint(
            "history_depth IS NULL OR (history_depth >= 1 AND history_depth <= 100000)",
            name="repos_history_depth_check",
        ),
        CheckConstraint(
            "max_snapshots IS NULL OR (max_snapshots >= 1 AND max_snapshots <= 100)",
            name="repos_max_snapshots_check",
        ),
        CheckConstraint(
            "poll_interval_seconds IS NULL OR (poll_interval_seconds >= 0 AND poll_interval_seconds <= 86400)",
            name="repos_poll_interval_seconds_check",
        ),
        CheckConstraint(
            "github_app_id IS NULL OR github_app_id >= 1",
            name="repos_github_app_id_check",
        ),
        CheckConstraint(
            "github_app_installation_id IS NULL OR github_app_installation_id >= 1",
            name="repos_github_app_installation_id_check",
        ),
        CheckConstraint(
            "(github_app_id IS NULL AND github_app_installation_id IS NULL "
            "AND github_app_private_key_env IS NULL AND github_app_private_key_file IS NULL) "
            "OR (forge = 'github' AND token_env IS NULL "
            "AND github_app_id IS NOT NULL AND github_app_installation_id IS NOT NULL "
            "AND ((github_app_private_key_env IS NOT NULL AND btrim(github_app_private_key_env) <> '' "
            "AND github_app_private_key_file IS NULL) "
            "OR (github_app_private_key_file IS NOT NULL AND btrim(github_app_private_key_file) <> '' "
            "AND github_app_private_key_env IS NULL)))",
            name="repos_github_app_config_check",
        ),
        CheckConstraint(
            "credential_profile_id IS NULL OR ("
            "forge IN ('github', 'gitlab') "
            "AND token_env IS NULL "
            "AND github_app_id IS NULL "
            "AND github_app_installation_id IS NULL "
            "AND github_app_private_key_env IS NULL "
            "AND github_app_private_key_file IS NULL)",
            name="repos_credential_profile_exclusivity_check",
        ),
        Index("idx_repos_enabled", "enabled", "index_enabled"),
        Index("idx_repos_discovery_source_id", "discovery_source_id"),
        Index("idx_repos_credential_profile_id", "credential_profile_id"),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    forge: str = Field(sa_column=Column(Text(), nullable=False))
    slug: str = Field(sa_column=Column(Text(), nullable=False))
    default_branch: str = Field(default="main", sa_column=Column(Text(), nullable=False, server_default=text("'main'")))
    tracked_branches: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB(astext_type=Text()), nullable=False, server_default=text("'[]'::jsonb")),
    )
    clone_url: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    token_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    webhook_secret_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    github_app_id: int | None = Field(default=None, sa_column=Column(BigInteger(), nullable=True))
    github_app_installation_id: int | None = Field(default=None, sa_column=Column(BigInteger(), nullable=True))
    github_app_private_key_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    github_app_private_key_file: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    credential_profile_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("forge_credentials.id", ondelete="RESTRICT"), nullable=True),
    )
    enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    index_enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    portal_enabled: bool | None = Field(default=None, sa_column=Column(Boolean(), nullable=True))
    history_depth: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    max_snapshots: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    poll_interval_seconds: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    discovery_source_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("discovery_sources.id", ondelete="SET NULL"), nullable=True),
    )
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class ApiToken(ApiIndexSQLModel, table=True):
    """SHA-256 hashed API token with role and repository scope metadata."""

    __tablename__ = "api_tokens"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("token_hash", name="api_tokens_token_hash_key"),
        CheckConstraint("role IN ('read', 'admin')", name="api_tokens_role_check"),
        CheckConstraint("scope_mode IN ('all_repos', 'selected_repos')", name="api_tokens_scope_mode_check"),
        CheckConstraint("role != 'admin' OR scope_mode = 'all_repos'", name="api_tokens_admin_scope_check"),
        CheckConstraint(
            "rate_limit_rpm IS NULL OR (rate_limit_rpm >= 1 AND rate_limit_rpm <= 100000)",
            name="api_tokens_rate_limit_rpm_check",
        ),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    name: str = Field(sa_column=Column(Text(), nullable=False))
    token_prefix: str = Field(sa_column=Column(Text(), nullable=False))
    token_hash: str = Field(sa_column=Column(Text(), nullable=False))
    role: str = Field(sa_column=Column(Text(), nullable=False))
    scope_mode: str = Field(
        default="all_repos", sa_column=Column(Text(), nullable=False, server_default=text("'all_repos'"))
    )
    rate_limit_rpm: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    expires_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    revoked_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    last_used_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    created_by: str = Field(default="admin", sa_column=Column(Text(), nullable=False, server_default=text("'admin'")))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class ApiTokenRepo(ApiIndexSQLModel, table=True):
    """Join table granting a selected_repos API token access to specific repositories."""

    __tablename__ = "api_token_repos"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("token_id", "repo_id", name="api_token_repos_pkey"),
        Index("idx_api_token_repos_repo_id", "repo_id"),
    )

    token_id: int = Field(
        sa_column=Column(BigInteger(), ForeignKey("api_tokens.id", ondelete="CASCADE"), nullable=False)
    )
    repo_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("repos.id", ondelete="CASCADE"), nullable=False))


class AuditEvent(ApiIndexSQLModel, table=True):
    """Append-only operational audit trail for administrative mutations."""

    __tablename__ = "audit_events"  # type: ignore[assignment]
    __table_args__ = (Index("idx_audit_events_created_at", desc("created_at")),)

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    actor: str = Field(sa_column=Column(Text(), nullable=False))
    action: str = Field(sa_column=Column(Text(), nullable=False))
    target_type: str = Field(sa_column=Column(Text(), nullable=False))
    target_id: str = Field(sa_column=Column(Text(), nullable=False))
    details: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB(astext_type=Text()), nullable=False, server_default=text("'{}'::jsonb")),
    )
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


# Lightweight Core TableClause references to worker-indexer tables (NOT bound to API_INDEX_METADATA!).
snapshots_table = sa.table(
    "snapshots",
    sa.column("id", BigInteger()),
    sa.column("repo_id", BigInteger()),
    sa.column("commit_sha", Text()),
    sa.column("branch", Text()),
    sa.column("schema_version", Text()),
    sa.column("embedding_schema_version", Text()),
    sa.column("uncompressed_sha256", Text()),
    sa.column("uncompressed_bytes", BigInteger()),
    sa.column("zstd_object_key", Text()),
    sa.column("zstd_sha256", Text()),
    sa.column("zstd_bytes", BigInteger()),
    sa.column("gzip_object_key", Text()),
    sa.column("gzip_sha256", Text()),
    sa.column("gzip_bytes", BigInteger()),
    sa.column("has_embeddings", Boolean()),
    sa.column("embedding_warning", Text()),
    sa.column("portal_prefix", Text()),
    sa.column("portal_built_at", DateTime(timezone=True)),
    sa.column("portal_warning", Text()),
    sa.column("is_latest", Boolean()),
    sa.column("built_at", DateTime(timezone=True)),
    sa.column("build_duration_ms", Integer()),
)

index_jobs_table = sa.table(
    "index_jobs",
    sa.column("id", BigInteger()),
    sa.column("repo_id", BigInteger()),
    sa.column("requested_sha", Text()),
    sa.column("branch", Text()),
    sa.column("trigger_source", Text()),
    sa.column("status", Text()),
    sa.column("priority", Integer()),
    sa.column("attempts", Integer()),
    sa.column("max_attempts", Integer()),
    sa.column("run_after", DateTime(timezone=True)),
    sa.column("worker_id", Text()),
    sa.column("lease_expires_at", DateTime(timezone=True)),
    sa.column("started_at", DateTime(timezone=True)),
    sa.column("finished_at", DateTime(timezone=True)),
    sa.column("snapshot_id", BigInteger()),
    sa.column("error_message", Text()),
    sa.column("created_at", DateTime(timezone=True)),
    sa.column("updated_at", DateTime(timezone=True)),
)

repo_poll_state_table = sa.table(
    "repo_poll_state",
    sa.column("repo_id", BigInteger()),
    sa.column("last_polled_at", DateTime(timezone=True)),
    sa.column("last_remote_sha", Text()),
    sa.column("poll_failure_count", Integer()),
    sa.column("next_poll_at", DateTime(timezone=True)),
    sa.column("updated_at", DateTime(timezone=True)),
)


__all__ = [
    "API_INDEX_METADATA",
    "ApiIndexSQLModel",
    "ApiToken",
    "ApiTokenRepo",
    "AuditEvent",
    "DiscoverySource",
    "ForgeCredential",
    "Repo",
    "ServerSettings",
    "index_jobs_table",
    "repo_poll_state_table",
    "snapshots_table",
]
