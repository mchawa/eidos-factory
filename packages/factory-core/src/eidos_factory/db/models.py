"""SQLModel table definitions mirroring the PostgreSQL schema (migrations 001 + 002 + 003 + 004)."""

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
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger(), primary_key=True, autoincrement=True))
    slug: str = Field(sa_column=Column(Text(), nullable=False))
    forge: str = Field(sa_column=Column(Text(), nullable=False))
    default_branch: str = Field(default="main", sa_column=Column(Text(), nullable=False, server_default=text("'main'")))
    internal_remote_url: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
    indexed_main_sha: str | None = Field(default=None, sa_column=Column(Text(), nullable=True))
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
