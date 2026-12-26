"""SQLModel table definitions mirroring the PostgreSQL schema (migrations 001 through 006)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlmodel import Field, SQLModel


class Repo(SQLModel, table=True):
    """Registered forge repository row."""

    __tablename__ = "repos"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("slug", name="repos_slug_key"),
        CheckConstraint("forge IN ('github', 'gitlab', 'bare_git')", name="repos_forge_check"),
        CheckConstraint(
            "index_history_depth IS NULL OR (index_history_depth >= 1 AND index_history_depth <= 100000)",
            name="repos_index_history_depth_check",
        ),
        CheckConstraint(
            "index_max_snapshots IS NULL OR (index_max_snapshots >= 1 AND index_max_snapshots <= 100)",
            name="repos_index_max_snapshots_check",
        ),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    slug: str = Field(sa_column=Column(Text(), nullable=False))
    forge: str = Field(sa_column=Column(Text(), nullable=False))
    default_branch: str = Field(default="main", sa_column=Column(Text(), nullable=False, server_default=text("'main'")))
    internal_remote_url: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    indexed_main_sha: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    clone_url: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    token_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    webhook_secret_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    api_base_url: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    index_enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    index_history_depth: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    index_max_snapshots: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class SpecAllocation(SQLModel, table=True):
    """Atomic sequence allocator preventing DLT-YYYY-NNN / EXP-YYYY-NNN collisions."""

    __tablename__ = "spec_allocations"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("repo_id", "prefix", "year", name="spec_allocations_pkey"),
        CheckConstraint("prefix IN ('DLT', 'EXP')", name="spec_allocations_prefix_check"),
    )

    repo_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("repos.id"), nullable=False))
    prefix: str = Field(sa_column=Column(Text(), nullable=False))
    year: int = Field(sa_column=Column(Integer(), nullable=False))
    last_seq: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))


class Ticket(SQLModel, table=True):
    """Mutable operational work-queue ticket state (including Phase 4 metric and draft_head_sha columns)."""

    __tablename__ = "tickets"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint(
            "repo_id",
            "external_forge",
            "external_issue_id",
            name="tickets_repo_id_external_forge_external_issue_id_key",
        ),
        CheckConstraint("mode IN ('direct', 'planned', 'exploration')", name="tickets_mode_check"),
        CheckConstraint(
            "state IN ("
            "'queued', 'triaging', 'planning', 'awaiting_spec_approval', "
            "'waiting_lock', 'building', 'verifying', 'reviewing', "
            "'awaiting_merge', 'merging', 'merged', 'blocked', 'failed', 'cancelled'"
            ")",
            name="tickets_state_check",
        ),
        Index(
            "uq_tickets_awaiting_approval_pr",
            "repo_id",
            "pr_number",
            unique=True,
            postgresql_where=text("state = 'awaiting_spec_approval' AND pr_number IS NOT NULL"),
        ),
        Index(
            "idx_tickets_parent_ticket_id",
            "parent_ticket_id",
            postgresql_where=text("parent_ticket_id IS NOT NULL"),
        ),
        Index("idx_tickets_repo_state", "repo_id", "state"),
        Index(
            "idx_tickets_repo_pr",
            "repo_id",
            "pr_number",
            postgresql_where=text("pr_number IS NOT NULL"),
        ),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    repo_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("repos.id"), nullable=False))
    parent_ticket_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("tickets.id"), nullable=True),
    )
    external_forge: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    external_issue_id: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    title: str = Field(sa_column=Column(Text(), nullable=False))
    body: str = Field(sa_column=Column(Text(), nullable=False))
    mode: str = Field(sa_column=Column(Text(), nullable=False))
    state: str = Field(sa_column=Column(Text(), nullable=False))
    branch_name: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    pr_number: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    exp_id: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    dlt_id: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    base_commit_sha: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    draft_head_sha: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    approved_contract_hash: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    approved_by: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    approved_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    priority: int = Field(default=100, sa_column=Column(Integer(), nullable=False, server_default=text("100")))
    attempts: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default=text("0")))
    max_attempts: int = Field(default=3, sa_column=Column(Integer(), nullable=False, server_default=text("3")))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    gate_passed_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    merged_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    missed_conflict: bool = Field(
        default=False,
        sa_column=Column(Boolean(), nullable=False, server_default=text("false")),
    )
    reverted: bool = Field(
        default=False,
        sa_column=Column(Boolean(), nullable=False, server_default=text("false")),
    )


class DeltaLock(SQLModel, table=True):
    """Cross-PR conflict ledger entry for DLT-* and Direct Mode scopes."""

    __tablename__ = "delta_locks"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("repo_id", "ticket_id", "scope_kind", "scope_key", name="delta_locks_pkey"),
        CheckConstraint(
            "scope_kind IN ('entity_direct', 'entity_blast_radius', 'file_path')",
            name="delta_locks_scope_kind_check",
        ),
        CheckConstraint(
            "operation IN ('add', 'modify', 'remove', 'deprecate', 'read_guard')",
            name="delta_locks_operation_check",
        ),
        CheckConstraint("lock_state IN ('declared', 'held', 'released')", name="delta_locks_lock_state_check"),
        Index(
            "idx_delta_locks_active",
            "repo_id",
            "scope_key",
            "lock_state",
            postgresql_where=text("lock_state IN ('declared', 'held')"),
        ),
    )

    repo_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("repos.id"), nullable=False))
    ticket_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False))
    scope_kind: str = Field(sa_column=Column(Text(), nullable=False))
    scope_key: str = Field(sa_column=Column(Text(), nullable=False))
    operation: str = Field(sa_column=Column(Text(), nullable=False))
    lock_state: str = Field(sa_column=Column(Text(), nullable=False))
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class WorkerRun(SQLModel, table=True):
    """Sandboxed harness execution receipt row."""

    __tablename__ = "worker_runs"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint(
            "stage IN ('triage', 'explore', 'plan', 'build', 'verify', 'review')",
            name="worker_runs_stage_check",
        ),
        Index("idx_worker_runs_ticket_id", "ticket_id"),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    ticket_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False))
    stage: str = Field(sa_column=Column(Text(), nullable=False))
    provider: str = Field(sa_column=Column(Text(), nullable=False))
    model: str = Field(sa_column=Column(Text(), nullable=False))
    harness: str = Field(sa_column=Column(Text(), nullable=False))
    sandbox_name: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    exit_code: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    input_tokens: int | None = Field(default=None, sa_column=Column(BigInteger(), nullable=True))
    output_tokens: int | None = Field(default=None, sa_column=Column(BigInteger(), nullable=True))
    patch_sha256: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    artifact_uri: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    agent_profile_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("agent_profiles.id", ondelete="SET NULL"), nullable=True),
    )
    agent_version: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    mcp_snapshot: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB(), nullable=True))
    started_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    finished_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class WaveBatch(SQLModel, table=True):
    """Batched wave merge coordination record."""

    __tablename__ = "wave_batches"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint(
            "state IN ('assembling', 'testing', 'bisecting', 'merged', 'aborted')",
            name="wave_batches_state_check",
        ),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    repo_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("repos.id"), nullable=False))
    wave_branch: str = Field(sa_column=Column(Text(), nullable=False))
    state: str = Field(sa_column=Column(Text(), nullable=False))
    ticket_ids: list[int] = Field(sa_column=Column(ARRAY(BigInteger()), nullable=False))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    merged_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class AuditEvent(SQLModel, table=True):
    """Append-only operational audit event with JSONB payload."""

    __tablename__ = "audit_events"  # type: ignore[assignment]
    __table_args__ = (Index("idx_audit_events_ticket_id", "ticket_id"),)

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    ticket_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True),
    )
    actor: str = Field(sa_column=Column(Text(), nullable=False))
    event_type: str = Field(sa_column=Column(Text(), nullable=False))
    payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB(), nullable=False, server_default=text("'{}'::jsonb")),
    )
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class StagedArtifact(SQLModel, table=True):
    """PostgreSQL-backed immutable verified patch and review verdict store for multi-replica workers."""

    __tablename__ = "staged_artifacts"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("patch_sha256", name="staged_artifacts_pkey"),
        Index("idx_staged_artifacts_repo_ticket", "repo_id", "ticket_id"),
    )

    patch_sha256: str = Field(sa_column=Column(Text(), nullable=False))
    repo_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("repos.id"), nullable=False))
    ticket_id: int = Field(sa_column=Column(BigInteger(), ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False))
    pr_number: int | None = Field(default=None, sa_column=Column(Integer(), nullable=True))
    branch: str = Field(sa_column=Column(Text(), nullable=False))
    base_head_sha: str = Field(sa_column=Column(Text(), nullable=False))
    spec_id: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    delta_path: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    spec_verified: bool = Field(
        default=False, sa_column=Column(Boolean(), nullable=False, server_default=text("false"))
    )
    payload: dict[str, Any] = Field(sa_column=Column(JSONB(), nullable=False))
    review_approved: bool | None = Field(default=None, sa_column=Column(Boolean(), nullable=True))
    review_reason: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class CircuitBreakerState(SQLModel, table=True):
    """Shared persistent wave/dispatch circuit-breaker state across control-plane replicas."""

    __tablename__ = "circuit_breaker_state"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("breaker_key", name="circuit_breaker_state_pkey"),
        CheckConstraint("state IN ('closed', 'open', 'half_open')", name="circuit_breaker_state_state_check"),
        CheckConstraint(
            "failure_rate >= 0.0 AND failure_rate <= 1.0",
            name="circuit_breaker_state_failure_rate_check",
        ),
    )

    breaker_key: str = Field(sa_column=Column(Text(), nullable=False))
    state: str = Field(default="closed", sa_column=Column(Text(), nullable=False, server_default=text("'closed'")))
    manual_override: bool = Field(
        default=False,
        sa_column=Column(Boolean(), nullable=False, server_default=text("false")),
    )
    failure_rate: float = Field(
        default=0.0,
        sa_column=Column(Double(), nullable=False, server_default=text("0.0")),
    )
    reason: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    updated_by: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class FactorySettings(SQLModel, table=True):
    """Singleton global control-plane settings row replacing factory.yaml."""

    __tablename__ = "factory_settings"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("id", name="factory_settings_pkey"),
        CheckConstraint("id = 1", name="factory_settings_id_check"),
        CheckConstraint("deployment_mode IN ('full', 'index_only')", name="factory_settings_deployment_mode_check"),
    )

    id: int = Field(default=1, sa_column=Column(Integer(), nullable=False, server_default=text("1")))
    factory_name: str = Field(
        default="eidos-factory",
        sa_column=Column(Text(), nullable=False, server_default=text("'eidos-factory'")),
    )
    setup_completed: bool = Field(
        default=False,
        sa_column=Column(Boolean(), nullable=False, server_default=text("false")),
    )
    deployment_mode: str = Field(
        default="full",
        sa_column=Column(Text(), nullable=False, server_default=text("'full'")),
    )
    remote_index_config: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB(), nullable=False, server_default=text("'{}'::jsonb")),
    )
    base_ref: str = Field(
        default="origin/main",
        sa_column=Column(Text(), nullable=False, server_default=text("'origin/main'")),
    )
    strict_drift: bool = Field(
        default=True,
        sa_column=Column(Boolean(), nullable=False, server_default=text("true")),
    )
    fail_on_warnings: bool = Field(
        default=True,
        sa_column=Column(Boolean(), nullable=False, server_default=text("true")),
    )
    spec_approval: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB(), nullable=False, server_default=text("'{}'::jsonb")),
    )
    protected_paths: list[str] = Field(
        default_factory=list,
        sa_column=Column(ARRAY(Text()), nullable=False, server_default=text("'{}'")),
    )
    merge_policy: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB(), nullable=False, server_default=text("'{}'::jsonb")),
    )
    temporal_address: str = Field(
        default="localhost:7233",
        sa_column=Column(Text(), nullable=False, server_default=text("'localhost:7233'")),
    )
    temporal_namespace: str = Field(
        default="default",
        sa_column=Column(Text(), nullable=False, server_default=text("'default'")),
    )
    temporal_task_queue: str = Field(
        default="eidos-factory",
        sa_column=Column(Text(), nullable=False, server_default=text("'eidos-factory'")),
    )
    holdout: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB(), nullable=True))
    allowed_egress_hosts: list[str] = Field(
        default_factory=list,
        sa_column=Column(ARRAY(Text()), nullable=False, server_default=text("'{}'")),
    )
    updated_by: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class ProviderConfigRow(SQLModel, table=True):
    """Model provider configuration storing env-var references and live concurrency caps."""

    __tablename__ = "provider_configs"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("name", name="provider_configs_pkey"),
        CheckConstraint(
            "max_concurrent_runs >= 1 AND max_concurrent_runs <= 5000",
            name="provider_configs_max_concurrent_runs_check",
        ),
        CheckConstraint(
            "backoff_max_retries >= 0 AND backoff_max_retries <= 20",
            name="provider_configs_backoff_max_retries_check",
        ),
    )

    name: str = Field(sa_column=Column(Text(), nullable=False))
    api_key_env: str = Field(sa_column=Column(Text(), nullable=False))
    max_concurrent_runs: int = Field(default=20, sa_column=Column(Integer(), nullable=False, server_default=text("20")))
    backoff_max_retries: int = Field(default=5, sa_column=Column(Integer(), nullable=False, server_default=text("5")))
    enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    updated_by: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class HarnessConfigRow(SQLModel, table=True):
    """ACP harness defaults (goose and opencode)."""

    __tablename__ = "harness_configs"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("name", name="harness_configs_pkey"),
        CheckConstraint("name IN ('goose', 'opencode')", name="harness_configs_name_check"),
        CheckConstraint(
            "default_timeout_seconds >= 30 AND default_timeout_seconds <= 86400",
            name="harness_configs_default_timeout_seconds_check",
        ),
        CheckConstraint(
            "max_turns_per_stage >= 1 AND max_turns_per_stage <= 500",
            name="harness_configs_max_turns_per_stage_check",
        ),
    )

    name: str = Field(sa_column=Column(Text(), nullable=False))
    image: str = Field(
        default="ghcr.io/mchawa/eidos-factory/worker:0.1",
        sa_column=Column(Text(), nullable=False, server_default=text("'ghcr.io/mchawa/eidos-factory/worker:0.1'")),
    )
    default_timeout_seconds: int = Field(
        default=1800,
        sa_column=Column(Integer(), nullable=False, server_default=text("1800")),
    )
    max_turns_per_stage: int = Field(default=40, sa_column=Column(Integer(), nullable=False, server_default=text("40")))
    enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    updated_by: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class McpServer(SQLModel, table=True):
    """Versioned HTTP-only MCP server registry row (never stores raw auth tokens)."""

    __tablename__ = "mcp_servers"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("slug", name="mcp_servers_slug_key"),
        CheckConstraint("transport IN ('streamable_http', 'sse')", name="mcp_servers_transport_check"),
        CheckConstraint("risk_level IN ('read_only', 'mutating', 'external')", name="mcp_servers_risk_level_check"),
        CheckConstraint("version >= 1", name="mcp_servers_version_check"),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    slug: str = Field(sa_column=Column(Text(), nullable=False))
    display_name: str = Field(sa_column=Column(Text(), nullable=False))
    transport: str = Field(sa_column=Column(Text(), nullable=False))
    url: str = Field(sa_column=Column(Text(), nullable=False))
    allow_private_host: bool = Field(
        default=False,
        sa_column=Column(Boolean(), nullable=False, server_default=text("false")),
    )
    auth_header_name: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    auth_token_env: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    risk_level: str = Field(
        default="read_only",
        sa_column=Column(Text(), nullable=False, server_default=text("'read_only'")),
    )
    declared_tools: list[str] = Field(
        default_factory=list,
        sa_column=Column(ARRAY(Text()), nullable=False, server_default=text("'{}'")),
    )
    version: int = Field(default=1, sa_column=Column(Integer(), nullable=False, server_default=text("1")))
    enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class AgentProfile(SQLModel, table=True):
    """Versioned operator-managed agent profile with prompt, harness, provider, concurrency, and tool allowlists."""

    __tablename__ = "agent_profiles"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("slug", name="agent_profiles_slug_key"),
        CheckConstraint(
            "role IN ('triage', 'researcher', 'planner', 'builder', 'reviewer')",
            name="agent_profiles_role_check",
        ),
        CheckConstraint(
            "max_concurrent_runs >= 1 AND max_concurrent_runs <= 5000",
            name="agent_profiles_max_concurrent_runs_check",
        ),
        CheckConstraint("version >= 1", name="agent_profiles_version_check"),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    slug: str = Field(sa_column=Column(Text(), nullable=False))
    display_name: str = Field(sa_column=Column(Text(), nullable=False))
    role: str = Field(sa_column=Column(Text(), nullable=False))
    harness_name: str = Field(sa_column=Column(Text(), ForeignKey("harness_configs.name"), nullable=False))
    provider_name: str | None = Field(default=None, sa_column=Column(Text(), ForeignKey("provider_configs.name")))
    model: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    max_concurrent_runs: int = Field(default=10, sa_column=Column(Integer(), nullable=False, server_default=text("10")))
    prompt_body: str = Field(sa_column=Column(Text(), nullable=False))
    allowed_builtins: list[str] = Field(
        default_factory=list,
        sa_column=Column(ARRAY(Text()), nullable=False, server_default=text("'{}'")),
    )
    allowed_tool_kinds: list[str] = Field(
        default_factory=list,
        sa_column=Column(ARRAY(Text()), nullable=False, server_default=text("'{}'")),
    )
    version: int = Field(default=1, sa_column=Column(Integer(), nullable=False, server_default=text("1")))
    enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class AgentProfileRevision(SQLModel, table=True):
    """Immutable revision snapshot for agent_profiles and mcp_servers supporting diff preview and rollback."""

    __tablename__ = "agent_profile_revisions"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("entity_kind", "entity_id", "version", name="agent_profile_revisions_entity_version_key"),
        CheckConstraint(
            "entity_kind IN ('agent_profile', 'mcp_server')",
            name="agent_profile_revisions_entity_kind_check",
        ),
        CheckConstraint("version >= 1", name="agent_profile_revisions_version_check"),
        Index("idx_agent_profile_revisions_entity", "entity_kind", "entity_id", "version"),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    entity_kind: str = Field(sa_column=Column(Text(), nullable=False))
    entity_id: int = Field(sa_column=Column(BigInteger(), nullable=False))
    version: int = Field(sa_column=Column(Integer(), nullable=False))
    snapshot: dict[str, Any] = Field(sa_column=Column(JSONB(), nullable=False))
    change_summary: str = Field(default="", sa_column=Column(Text(), nullable=False, server_default=text("''")))
    changed_by: str = Field(default="system", sa_column=Column(Text(), nullable=False, server_default=text("'system'")))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class AgentProfileMcp(SQLModel, table=True):
    """Attachment binding an MCP server to an agent profile with deny-by-default allowed_tools."""

    __tablename__ = "agent_profile_mcps"  # type: ignore[assignment]
    __table_args__ = (PrimaryKeyConstraint("agent_profile_id", "mcp_server_id", name="agent_profile_mcps_pkey"),)

    agent_profile_id: int = Field(
        sa_column=Column(BigInteger(), ForeignKey("agent_profiles.id", ondelete="CASCADE"), nullable=False)
    )
    mcp_server_id: int = Field(
        sa_column=Column(BigInteger(), ForeignKey("mcp_servers.id", ondelete="RESTRICT"), nullable=False)
    )
    allowed_tools: list[str] = Field(
        default_factory=list,
        sa_column=Column(ARRAY(Text()), nullable=False, server_default=text("'{}'")),
    )


class AllocationRule(SQLModel, table=True):
    """Priority-ordered agent routing rule matching (repo, mode, stage, domain_tag, label_tag)."""

    __tablename__ = "allocation_rules"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint(
            "mode IS NULL OR mode IN ('direct', 'planned', 'exploration')",
            name="allocation_rules_mode_check",
        ),
        CheckConstraint(
            "stage IN ('triage', 'research', 'plan', 'build', 'review')",
            name="allocation_rules_stage_check",
        ),
        Index("idx_allocation_rules_stage_prio", "stage", "priority"),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    repo_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("repos.id", ondelete="CASCADE"), nullable=True),
    )
    mode: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    stage: str = Field(sa_column=Column(Text(), nullable=False))
    domain_tag: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    label_tag: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    priority: int = Field(default=100, sa_column=Column(Integer(), nullable=False, server_default=text("100")))
    agent_profile_id: int = Field(
        sa_column=Column(BigInteger(), ForeignKey("agent_profiles.id", ondelete="RESTRICT"), nullable=False)
    )
    enabled: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=text("true")))
    created_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )


class RuntimeLease(SQLModel, table=True):
    """Cross-replica concurrency lease enforcing per-provider and per-agent caps with TTL heartbeat."""

    __tablename__ = "runtime_leases"  # type: ignore[assignment]
    __table_args__ = (
        PrimaryKeyConstraint("lease_id", name="runtime_leases_pkey"),
        Index("idx_runtime_leases_expires_at", "expires_at"),
        Index("idx_runtime_leases_provider_agent", "provider_name", "agent_profile_id"),
    )

    lease_id: str = Field(sa_column=Column(Text(), nullable=False))
    provider_name: str = Field(sa_column=Column(Text(), nullable=False))
    agent_profile_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("agent_profiles.id", ondelete="SET NULL"), nullable=True),
    )
    ticket_id: int | None = Field(
        default=None,
        sa_column=Column(BigInteger(), ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True),
    )
    worker_id: str = Field(sa_column=Column(Text(), nullable=False))
    acquired_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    heartbeat_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
