"""Operational state store, atomic spec ID allocator, lock repository, and console queries."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import batched
from typing import Any, Literal, Protocol, cast

from sqlalchemy import and_, case, func, not_, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlmodel import col

from eidos_factory.db.models import (
    AuditEvent,
    DeltaLock,
    Repo,
    SpecAllocation,
    StagedArtifact,
    Ticket,
    WaveBatch,
    WorkerRun,
)

ForgeKind = Literal["github", "gitlab", "bare_git"]
SpecPrefix = Literal["DLT", "EXP"]
TicketMode = Literal["direct", "planned", "exploration"]
TicketState = Literal[
    "queued",
    "triaging",
    "planning",
    "awaiting_spec_approval",
    "waiting_lock",
    "building",
    "verifying",
    "reviewing",
    "awaiting_merge",
    "merging",
    "merged",
    "blocked",
    "failed",
    "cancelled",
]
LockScopeKind = Literal["entity_direct", "entity_blast_radius", "file_path"]
LockOperation = Literal["add", "modify", "remove", "deprecate", "read_guard"]
LockState = Literal["declared", "held", "released"]
WorkerStage = Literal["triage", "explore", "plan", "build", "verify", "review"]
WaveBatchState = Literal["assembling", "testing", "bisecting", "merged", "aborted"]

WRITE_LOCK_OPERATIONS: frozenset[LockOperation] = frozenset({"add", "modify", "remove", "deprecate"})
_VALID_SPEC_PREFIXES: frozenset[str] = frozenset({"DLT", "EXP"})
_MAX_SPEC_SEQ: int = 2_147_483_646  # Keep room for subsequent allocate_spec_seq (+1) within PostgreSQL INT4.
RETRYABLE_TICKET_STATES: frozenset[TicketState] = frozenset({"failed", "blocked", "cancelled"})
_MAX_BIGINT = (1 << 63) - 1
ALL_TICKET_STATES: tuple[TicketState, ...] = (
    "queued",
    "triaging",
    "planning",
    "awaiting_spec_approval",
    "waiting_lock",
    "building",
    "verifying",
    "reviewing",
    "awaiting_merge",
    "merging",
    "merged",
    "blocked",
    "failed",
    "cancelled",
)


def _validate_spec_seq_args(prefix: SpecPrefix, year: int, *, min_seq: int | None = None) -> None:
    """Validate spec sequence arguments against PostgreSQL CHECK and INT4 bounds."""
    if prefix not in _VALID_SPEC_PREFIXES:
        raise ValueError(f"prefix must be 'DLT' or 'EXP', got {prefix!r}.")
    if isinstance(year, bool) or not isinstance(year, int) or year < 2000 or year > 9999:
        raise ValueError(f"year must be an integer between 2000 and 9999, got {year!r}.")
    if min_seq is not None and (
        isinstance(min_seq, bool) or not isinstance(min_seq, int) or min_seq < 1 or min_seq > _MAX_SPEC_SEQ
    ):
        raise ValueError(f"min_seq must be an integer between 1 and {_MAX_SPEC_SEQ}, got {min_seq!r}.")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _escape_ilike(value: str) -> str:
    """Escape SQL ILIKE wildcard characters so queries perform literal substring matching."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def locks_conflict(op_a: LockOperation, op_b: LockOperation) -> bool:
    """Return True if two lock operations on the same (repo_id, scope_key) conflict."""
    return op_a in WRITE_LOCK_OPERATIONS or op_b in WRITE_LOCK_OPERATIONS


def _deduplicate_lock_requests(locks: Sequence[LockRequest]) -> list[LockRequest]:
    """Deduplicate by (scope_kind, scope_key) without ever downgrading a write lock to read_guard."""
    merged: dict[tuple[LockScopeKind, str], LockRequest] = {}
    for req in locks:
        key = (req.scope_kind, req.scope_key)
        existing = merged.get(key)
        if existing is None or (existing.operation == "read_guard" and req.operation in WRITE_LOCK_OPERATIONS):
            merged[key] = req
    return list(merged.values())


@dataclass(frozen=True, slots=True)
class RepoRecord:
    """Registered forge repository row from repos."""

    id: int
    slug: str
    forge: ForgeKind
    default_branch: str = "main"
    internal_remote_url: str | None = None
    indexed_main_sha: str | None = None
    created_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class LockRequest:
    """One lock entry declared by a ticket."""

    scope_kind: LockScopeKind
    scope_key: str
    operation: LockOperation


@dataclass(frozen=True, slots=True)
class DeltaLockRecord:
    """Row from delta_locks."""

    repo_id: int
    ticket_id: int
    scope_kind: LockScopeKind
    scope_key: str
    operation: LockOperation
    lock_state: LockState
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class LockAcquireResult:
    """Outcome of attempting to acquire all requested locks atomically."""

    acquired: bool
    conflicting_ticket_ids: tuple[int, ...] = ()
    conflicting_scope_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TicketRecord:
    """Mutable operational ticket row from tickets."""

    id: int
    repo_id: int
    title: str
    body: str
    mode: TicketMode
    state: TicketState
    priority: int = 100
    external_forge: str | None = None
    external_issue_id: str | None = None
    branch_name: str | None = None
    pr_number: int | None = None
    exp_id: str | None = None
    dlt_id: str | None = None
    base_commit_sha: str | None = None
    draft_head_sha: str | None = None
    approved_contract_hash: str | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)
    parent_ticket_id: int | None = None
    attempts: int = 0
    max_attempts: int = 3
    gate_passed_at: datetime | None = None
    merged_at: datetime | None = None
    missed_conflict: bool = False
    reverted: bool = False


@dataclass(frozen=True, slots=True)
class WorkerRunRecord:
    """Sandboxed harness execution receipt row from worker_runs."""

    id: int
    ticket_id: int
    stage: WorkerStage
    provider: str
    model: str
    harness: str
    sandbox_name: str | None = None
    exit_code: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    patch_sha256: str | None = None
    artifact_uri: str | None = None
    started_at: datetime = field(default_factory=_utc_now)
    finished_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class WaveBatchRecord:
    """Batched wave merge coordination record from wave_batches."""

    id: int
    repo_id: int
    wave_branch: str
    state: WaveBatchState
    ticket_ids: tuple[int, ...] = ()
    created_at: datetime = field(default_factory=_utc_now)
    merged_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AuditEventRecord:
    """Append-only record in audit_events."""

    ticket_id: int | None
    actor: str
    event_type: str
    payload: dict[str, Any]
    created_at: datetime = field(default_factory=_utc_now)
    id: int | None = None


def _ticket_model_to_record(row: Ticket) -> TicketRecord:
    return TicketRecord(
        id=int(row.id or 0),
        repo_id=int(row.repo_id),
        title=str(row.title),
        body=str(row.body),
        mode=cast(TicketMode, row.mode),
        state=cast(TicketState, row.state),
        priority=int(row.priority),
        external_forge=row.external_forge,
        external_issue_id=row.external_issue_id,
        branch_name=row.branch_name,
        pr_number=row.pr_number,
        exp_id=row.exp_id,
        dlt_id=row.dlt_id,
        base_commit_sha=row.base_commit_sha,
        draft_head_sha=row.draft_head_sha,
        approved_contract_hash=row.approved_contract_hash,
        approved_by=row.approved_by,
        approved_at=row.approved_at,
        created_at=row.created_at or _utc_now(),
        updated_at=row.updated_at or _utc_now(),
        parent_ticket_id=row.parent_ticket_id,
        attempts=int(row.attempts),
        max_attempts=int(row.max_attempts),
        gate_passed_at=row.gate_passed_at,
        merged_at=row.merged_at,
        missed_conflict=bool(row.missed_conflict),
        reverted=bool(row.reverted),
    )


def _repo_model_to_record(row: Repo) -> RepoRecord:
    return RepoRecord(
        id=int(row.id or 0),
        slug=str(row.slug),
        forge=cast(ForgeKind, row.forge),
        default_branch=str(row.default_branch),
        internal_remote_url=row.internal_remote_url,
        indexed_main_sha=row.indexed_main_sha,
        created_at=row.created_at or _utc_now(),
    )


def _worker_run_model_to_record(row: WorkerRun) -> WorkerRunRecord:
    return WorkerRunRecord(
        id=int(row.id or 0),
        ticket_id=int(row.ticket_id),
        stage=cast(WorkerStage, row.stage),
        provider=str(row.provider),
        model=str(row.model),
        harness=str(row.harness),
        sandbox_name=row.sandbox_name,
        exit_code=row.exit_code,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        patch_sha256=row.patch_sha256,
        artifact_uri=row.artifact_uri,
        started_at=row.started_at or _utc_now(),
        finished_at=row.finished_at,
    )


def _wave_batch_model_to_record(row: WaveBatch) -> WaveBatchRecord:
    return WaveBatchRecord(
        id=int(row.id or 0),
        repo_id=int(row.repo_id),
        wave_branch=str(row.wave_branch),
        state=cast(WaveBatchState, row.state),
        ticket_ids=tuple(int(tid) for tid in (row.ticket_ids or ())),
        created_at=row.created_at or _utc_now(),
        merged_at=row.merged_at,
    )


def _audit_model_to_record(row: AuditEvent) -> AuditEventRecord:
    return AuditEventRecord(
        id=int(row.id) if row.id is not None else None,
        ticket_id=int(row.ticket_id) if row.ticket_id is not None else None,
        actor=str(row.actor),
        event_type=str(row.event_type),
        payload=dict(row.payload or {}),
        created_at=row.created_at or _utc_now(),
    )


def _lock_model_to_record(row: DeltaLock) -> DeltaLockRecord:
    return DeltaLockRecord(
        repo_id=int(row.repo_id),
        ticket_id=int(row.ticket_id),
        scope_kind=cast(LockScopeKind, row.scope_kind),
        scope_key=str(row.scope_key),
        operation=cast(LockOperation, row.operation),
        lock_state=cast(LockState, row.lock_state),
        updated_at=row.updated_at or _utc_now(),
    )


class FactoryStateStore(Protocol):
    """Persistence contract backed by PostgreSQL in production or memory in tests."""

    async def register_repo(
        self,
        slug: str,
        forge: ForgeKind,
        *,
        default_branch: str = "main",
        internal_remote_url: str | None = None,
    ) -> RepoRecord:
        """Idempotently register or update a forge repository row and return its persisted record."""
        ...

    async def get_repo_by_forge_slug(self, forge: ForgeKind, slug: str) -> RepoRecord | None:
        """Look up a registered repository row case-insensitively by (forge, slug)."""
        ...

    async def upsert_ticket(
        self,
        ticket_id: int,
        *,
        repo_id: int,
        title: str,
        body: str,
        mode: TicketMode,
        state: TicketState = "queued",
        priority: int = 100,
    ) -> TicketRecord:
        """Ensure a tickets row exists for ticket_id before locks, runs, or artifacts reference it."""
        ...

    async def record_draft_pr(
        self,
        ticket_id: int,
        *,
        pr_number: int,
        branch_name: str,
        draft_head_sha: str,
        dlt_id: str | None = None,
        approved_contract_hash: str | None = None,
        state: TicketState = "awaiting_spec_approval",
    ) -> None:
        """Persist PR metadata (Stage 1 Draft or Direct Mode published PR) and transition ticket state."""
        ...

    async def record_ticket_pr_closed(
        self,
        repo_id: int,
        pr_number: int,
        *,
        merged: bool,
    ) -> list[int]:
        """Transition open ticket(s) bound to (repo_id, pr_number) on PR/MR merge or close and release locks."""
        ...

    async def record_worker_run(
        self,
        *,
        ticket_id: int,
        stage: str,
        provider: str,
        model: str,
        harness: str,
        exit_code: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        patch_sha256: str | None = None,
        artifact_uri: str | None = None,
        sandbox_name: str | None = None,
    ) -> int:
        """Persist a sandboxed stage run receipt into worker_runs and return its row ID."""
        ...

    async def record_wave_batch(
        self,
        *,
        repo_id: int,
        wave_branch: str,
        state: str,
        ticket_ids: Sequence[int],
    ) -> int:
        """Persist a wave batch record into wave_batches and return its row ID."""
        ...

    async def save_staged_artifact_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        spec_id: str | None,
        delta_path: str | None,
        spec_verified: bool,
        payload: Mapping[str, Any],
    ) -> None:
        """Persist an immutable verified patch artifact row in staged_artifacts."""
        ...

    async def load_staged_artifact_row(self, patch_sha256: str) -> dict[str, Any] | None:
        """Load a staged_artifacts JSON payload by canonical patch_sha256 digest."""
        ...

    async def save_staged_review_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        approved: bool,
        reason: str,
    ) -> None:
        """Record an independent review verdict on a matching staged_artifacts row."""
        ...

    async def load_staged_review_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
    ) -> bool:
        """Return True iff the staged_artifacts row matches metadata and has review_approved=True."""
        ...

    async def allocate_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int) -> int:
        """Atomically increment and return the next sequence integer for (repo_id, prefix, year)."""
        ...

    async def advance_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int, min_seq: int) -> int:
        """Idempotently advance last_seq to at least min_seq without ever moving backward."""
        ...

    async def try_acquire_locks(
        self,
        repo_id: int,
        ticket_id: int,
        locks: Sequence[LockRequest],
    ) -> LockAcquireResult:
        """Atomically acquire all requested locks or leave unheld entries declared on conflict."""
        ...

    async def release_locks(self, repo_id: int, ticket_id: int) -> int:
        """Release all declared/held locks for a ticket and return rows updated."""
        ...

    async def list_active_locks(self, repo_id: int) -> list[DeltaLockRecord]:
        """List all locks in declared or held state for a repository."""
        ...

    async def record_ticket_approval(
        self,
        ticket_id: int,
        *,
        approved_contract_hash: str,
        approved_by: str,
        approved_at: datetime | None = None,
    ) -> None:
        """Persist Option 1 PR approval hash metadata for a ticket."""
        ...

    async def update_ticket_state(self, ticket_id: int, state: TicketState) -> None:
        """Transition a ticket's operational state."""
        ...

    async def append_audit_event(
        self,
        *,
        ticket_id: int | None,
        actor: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        """Append an immutable event to audit_events."""
        ...

    async def find_waiting_ticket_by_pr(
        self,
        repo_id: int,
        pr_number: int,
        *,
        head_sha: str | None = None,
    ) -> tuple[int, str] | None:
        """Return (ticket_id, approved_contract_hash) for a ticket awaiting approval on pr_number."""
        ...

    async def list_repos(self) -> list[RepoRecord]:
        """Return all registered repositories ordered by id."""
        ...

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        """Return a single registered repository by id, or None."""
        ...

    async def create_ticket(
        self,
        *,
        repo_id: int,
        title: str,
        body: str,
        mode: TicketMode,
        priority: int = 100,
        ticket_id: int | None = None,
        parent_ticket_id: int | None = None,
        external_forge: str | None = None,
        external_issue_id: str | None = None,
    ) -> TicketRecord:
        """Create and persist a new queued ticket row."""
        ...

    async def fetch_ticket(self, ticket_id: int) -> TicketRecord | None:
        """Return a single ticket by id, or None if missing."""
        ...

    async def fetch_tickets_by_ids(self, ticket_ids: Sequence[int]) -> list[TicketRecord]:
        """Return tickets matching the requested IDs without fixed-limit truncation."""
        ...

    async def list_recent_tickets_for_metrics(
        self,
        *,
        repo_id: int | None = None,
        limit: int = 1000,
    ) -> list[TicketRecord]:
        """Return recent non-cancelled tickets ordered newest-first for readiness metrics."""
        ...

    async def claim_ticket_approval(
        self,
        ticket_id: int,
        *,
        expected_contract_hash: str,
        approved_by: str,
        approved_at: datetime | None = None,
    ) -> bool:
        """Atomically transition awaiting_spec_approval -> waiting_lock when contract hash matches."""
        ...

    async def release_ticket_approval_claim(
        self,
        ticket_id: int,
        *,
        expected_approved_by: str,
        restore_approved_by: str | None = None,
        restore_approved_at: datetime | None = None,
    ) -> bool:
        """Conditionally roll back a waiting_lock approval claim to awaiting_spec_approval when signaling fails."""
        ...

    async def list_tickets(
        self,
        *,
        repo_id: int | None = None,
        state: TicketState | None = None,
        mode: TicketMode | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[TicketRecord], int]:
        """List tickets matching filters with total match count."""
        ...

    async def count_tickets_by_state(self, *, repo_id: int | None = None) -> dict[str, int]:
        """Return ticket counts grouped across all operational states."""
        ...

    async def list_child_tickets(self, parent_ticket_id: int) -> list[TicketRecord]:
        """List child tickets spawned from a parent exploration/ticket."""
        ...

    async def retry_ticket(self, ticket_id: int) -> TicketRecord:
        """Increment attempts and transition a failed/blocked/cancelled ticket back to queued."""
        ...

    async def update_ticket_flags(
        self,
        ticket_id: int,
        *,
        missed_conflict: bool | None = None,
        reverted: bool | None = None,
    ) -> TicketRecord:
        """Update readiness outcome flags (missed_conflict, reverted) for a ticket."""
        ...

    async def list_ticket_locks(self, ticket_id: int, *, active_only: bool = False) -> list[DeltaLockRecord]:
        """List delta_locks associated with a single ticket."""
        ...

    async def list_all_active_locks(self, *, repo_id: int | None = None) -> list[DeltaLockRecord]:
        """List active declared/held locks across all repos or one repo."""
        ...

    async def list_worker_runs(
        self,
        *,
        ticket_id: int | None = None,
        active_only: bool = False,
        limit: int = 100,
    ) -> list[WorkerRunRecord]:
        """List worker_runs filtered by ticket_id or unfinished status."""
        ...

    async def summarize_worker_runs_by_ticket(
        self,
        ticket_ids: Sequence[int],
    ) -> dict[int, tuple[int, float]]:
        """Return {ticket_id: (total_tokens, compute_seconds)} aggregated across worker_runs."""
        ...

    async def list_wave_batches(
        self,
        *,
        repo_id: int | None = None,
        state: WaveBatchState | None = None,
        limit: int = 50,
    ) -> list[WaveBatchRecord]:
        """List wave_batches ordered newest-first."""
        ...

    async def list_audit_events(
        self,
        *,
        ticket_id: int | None = None,
        actor: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[AuditEventRecord], int]:
        """List append-only audit_events newest-first with total count."""
        ...


class InMemoryFactoryStateStore:
    """Single-loop task-safe in-memory state store mirroring PostgreSQL semantics for tests."""

    def __init__(self) -> None:
        self._guard = asyncio.Lock()
        self._repos: dict[int, RepoRecord] = {}
        self._next_repo_id = 1
        self._spec_allocations: dict[tuple[int, SpecPrefix, int], int] = {}
        self._locks: dict[tuple[int, int, LockScopeKind, str], DeltaLockRecord] = {}
        self._tickets: dict[int, TicketRecord] = {}
        self._worker_runs: list[WorkerRunRecord] = []
        self._wave_batches: list[WaveBatchRecord] = []
        self._staged_artifacts: dict[str, dict[str, Any]] = {}
        self._audit_events: list[AuditEventRecord] = []

    def seed_repo(self, repo: RepoRecord) -> None:
        """Insert or replace a repo record during test setup."""
        self._repos[repo.id] = repo

    def seed_ticket(self, ticket: TicketRecord) -> None:
        """Insert or replace a ticket record during single-loop test setup."""
        self._tickets[ticket.id] = ticket

    def seed_worker_run(self, run: WorkerRunRecord) -> None:
        """Append a worker run receipt during test setup."""
        self._worker_runs.append(run)

    def seed_wave_batch(self, batch: WaveBatchRecord) -> None:
        """Append a wave batch record during test setup."""
        self._wave_batches.append(batch)

    def get_ticket(self, ticket_id: int) -> TicketRecord | None:
        """Return a ticket record if present."""
        return self._tickets.get(ticket_id)

    @property
    def worker_runs(self) -> tuple[WorkerRunRecord, ...]:
        """Return recorded worker stage execution receipts."""
        return tuple(self._worker_runs)

    @property
    def wave_batches(self) -> tuple[WaveBatchRecord, ...]:
        """Return recorded wave batches."""
        return tuple(self._wave_batches)

    @property
    def audit_events(self) -> tuple[AuditEventRecord, ...]:
        """Return recorded audit events."""
        return tuple(self._audit_events)

    async def register_repo(
        self,
        slug: str,
        forge: ForgeKind,
        *,
        default_branch: str = "main",
        internal_remote_url: str | None = None,
    ) -> RepoRecord:
        norm_slug = slug.strip("/").lower()
        async with self._guard:
            for existing in self._repos.values():
                if existing.slug.lower() == norm_slug:
                    updated = RepoRecord(
                        id=existing.id,
                        slug=norm_slug,
                        forge=forge,
                        default_branch=default_branch,
                        internal_remote_url=internal_remote_url,
                        created_at=existing.created_at,
                    )
                    self._repos[existing.id] = updated
                    return updated
            repo_id = self._next_repo_id
            self._next_repo_id += 1
            rec = RepoRecord(
                id=repo_id,
                slug=norm_slug,
                forge=forge,
                default_branch=default_branch,
                internal_remote_url=internal_remote_url,
            )
            self._repos[repo_id] = rec
            return rec

    async def get_repo_by_forge_slug(self, forge: ForgeKind, slug: str) -> RepoRecord | None:
        norm = slug.strip("/").lower()
        async with self._guard:
            for rec in self._repos.values():
                if rec.forge == forge and rec.slug.strip("/").lower() == norm:
                    return rec
            return None

    async def upsert_ticket(
        self,
        ticket_id: int,
        *,
        repo_id: int,
        title: str,
        body: str,
        mode: TicketMode,
        state: TicketState = "queued",
        priority: int = 100,
    ) -> TicketRecord:
        async with self._guard:
            existing = self._tickets.get(ticket_id)
            if existing is not None:
                return existing
            now = _utc_now()
            rec = TicketRecord(
                id=ticket_id,
                repo_id=repo_id,
                title=title,
                body=body,
                mode=mode,
                state=state,
                priority=priority,
                created_at=now,
                updated_at=now,
            )
            self._tickets[ticket_id] = rec
            return rec

    async def record_draft_pr(
        self,
        ticket_id: int,
        *,
        pr_number: int,
        branch_name: str,
        draft_head_sha: str,
        dlt_id: str | None = None,
        approved_contract_hash: str | None = None,
        state: TicketState = "awaiting_spec_approval",
    ) -> None:
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise KeyError(f"Ticket {ticket_id} not found.")
            stamp = _utc_now()
            self._tickets[ticket_id] = TicketRecord(
                id=ticket.id,
                repo_id=ticket.repo_id,
                title=ticket.title,
                body=ticket.body,
                mode=ticket.mode,
                state=state,
                priority=ticket.priority,
                external_forge=ticket.external_forge,
                external_issue_id=ticket.external_issue_id,
                branch_name=branch_name,
                pr_number=pr_number,
                exp_id=ticket.exp_id,
                dlt_id=dlt_id or ticket.dlt_id,
                base_commit_sha=ticket.base_commit_sha,
                draft_head_sha=draft_head_sha.strip(),
                approved_contract_hash=(
                    approved_contract_hash.strip().lower()
                    if approved_contract_hash is not None
                    else ticket.approved_contract_hash
                ),
                approved_by=ticket.approved_by,
                approved_at=ticket.approved_at,
                merged_at=ticket.merged_at,
                created_at=ticket.created_at,
                updated_at=stamp,
            )

    async def record_ticket_pr_closed(
        self,
        repo_id: int,
        pr_number: int,
        *,
        merged: bool,
    ) -> list[int]:
        now = _utc_now()
        target_state: TicketState = "merged" if merged else "cancelled"
        released_tickets: list[int] = []
        async with self._guard:
            for tid, ticket in list(self._tickets.items()):
                if (
                    ticket.repo_id == repo_id
                    and ticket.pr_number == pr_number
                    and ticket.state not in ("merged", "cancelled")
                ):
                    self._tickets[tid] = TicketRecord(
                        id=ticket.id,
                        repo_id=ticket.repo_id,
                        title=ticket.title,
                        body=ticket.body,
                        mode=ticket.mode,
                        state=target_state,
                        priority=ticket.priority,
                        external_forge=ticket.external_forge,
                        external_issue_id=ticket.external_issue_id,
                        branch_name=ticket.branch_name,
                        pr_number=ticket.pr_number,
                        exp_id=ticket.exp_id,
                        dlt_id=ticket.dlt_id,
                        base_commit_sha=ticket.base_commit_sha,
                        draft_head_sha=ticket.draft_head_sha,
                        approved_contract_hash=ticket.approved_contract_hash,
                        approved_by=ticket.approved_by,
                        approved_at=ticket.approved_at,
                        merged_at=now if merged else ticket.merged_at,
                        created_at=ticket.created_at,
                        updated_at=now,
                    )
                    for key, lock in list(self._locks.items()):
                        if lock.repo_id == repo_id and lock.ticket_id == tid and lock.lock_state != "released":
                            self._locks[key] = DeltaLockRecord(
                                repo_id=lock.repo_id,
                                ticket_id=lock.ticket_id,
                                scope_kind=lock.scope_kind,
                                scope_key=lock.scope_key,
                                operation=lock.operation,
                                lock_state="released",
                                updated_at=now,
                            )
                    released_tickets.append(tid)
        return sorted(released_tickets)

    async def record_worker_run(
        self,
        *,
        ticket_id: int,
        stage: str,
        provider: str,
        model: str,
        harness: str,
        exit_code: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        patch_sha256: str | None = None,
        artifact_uri: str | None = None,
        sandbox_name: str | None = None,
    ) -> int:
        async with self._guard:
            run_id = len(self._worker_runs) + 1
            now = _utc_now()
            self._worker_runs.append(
                WorkerRunRecord(
                    id=run_id,
                    ticket_id=ticket_id,
                    stage=cast(WorkerStage, stage),
                    provider=provider,
                    model=model,
                    harness=harness,
                    exit_code=exit_code,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    patch_sha256=patch_sha256,
                    artifact_uri=artifact_uri,
                    sandbox_name=sandbox_name,
                    started_at=now,
                    finished_at=now,
                )
            )
            return run_id

    async def record_wave_batch(
        self,
        *,
        repo_id: int,
        wave_branch: str,
        state: str,
        ticket_ids: Sequence[int],
    ) -> int:
        async with self._guard:
            batch_id = len(self._wave_batches) + 1
            self._wave_batches.append(
                WaveBatchRecord(
                    id=batch_id,
                    repo_id=repo_id,
                    wave_branch=wave_branch,
                    state=cast(WaveBatchState, state),
                    ticket_ids=tuple(int(t) for t in ticket_ids),
                )
            )
            return batch_id

    async def save_staged_artifact_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        spec_id: str | None,
        delta_path: str | None,
        spec_verified: bool,
        payload: Mapping[str, Any],
    ) -> None:
        digest = patch_sha256.strip().lower()
        async with self._guard:
            existing = self._staged_artifacts.get(digest)
            if existing is not None:
                if existing["payload"] != dict(payload):
                    raise FileExistsError(f"Artifact digest collision for '{digest}'.")
                return
            self._staged_artifacts[digest] = {
                "patch_sha256": digest,
                "repo_id": repo_id,
                "ticket_id": ticket_id,
                "pr_number": pr_number,
                "branch": branch,
                "base_head_sha": base_head_sha,
                "spec_id": spec_id,
                "delta_path": delta_path,
                "spec_verified": spec_verified,
                "payload": dict(payload),
                "review_approved": None,
                "review_reason": None,
            }

    async def load_staged_artifact_row(self, patch_sha256: str) -> dict[str, Any] | None:
        digest = patch_sha256.strip().lower()
        async with self._guard:
            row = self._staged_artifacts.get(digest)
            return dict(row["payload"]) if row is not None else None

    async def save_staged_review_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        approved: bool,
        reason: str,
    ) -> None:
        digest = patch_sha256.strip().lower()
        async with self._guard:
            row = self._staged_artifacts.get(digest)
            if row is None:
                raise KeyError(f"Staged artifact '{digest}' not found.")
            if (
                row["repo_id"] != repo_id
                or row["ticket_id"] != ticket_id
                or row["spec_id"] != spec_id
                or row["pr_number"] != pr_number
            ):
                raise ValueError("Staged artifact metadata mismatch when recording review.")
            row["review_approved"] = approved
            row["review_reason"] = reason[:300]

    async def load_staged_review_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
    ) -> bool:
        digest = patch_sha256.strip().lower()
        async with self._guard:
            row = self._staged_artifacts.get(digest)
            if row is None:
                return False
            return (
                row["repo_id"] == repo_id
                and row["ticket_id"] == ticket_id
                and row["spec_id"] == spec_id
                and row["pr_number"] == pr_number
                and row["review_approved"] is True
            )

    async def allocate_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int) -> int:
        _validate_spec_seq_args(prefix, year)
        async with self._guard:
            key = (repo_id, prefix, year)
            next_seq = self._spec_allocations.get(key, 0) + 1
            self._spec_allocations[key] = next_seq
            return next_seq

    async def advance_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int, min_seq: int) -> int:
        _validate_spec_seq_args(prefix, year, min_seq=min_seq)
        async with self._guard:
            key = (repo_id, prefix, year)
            updated = max(self._spec_allocations.get(key, 0), min_seq)
            self._spec_allocations[key] = updated
            return updated

    async def try_acquire_locks(
        self,
        repo_id: int,
        ticket_id: int,
        locks: Sequence[LockRequest],
    ) -> LockAcquireResult:
        deduped = _deduplicate_lock_requests(locks)
        if not deduped:
            return LockAcquireResult(acquired=True)
        now = _utc_now()
        async with self._guard:
            conflicting_tickets: set[int] = set()
            conflicting_scopes: set[str] = set()
            for req in deduped:
                for existing in self._locks.values():
                    if (
                        existing.repo_id == repo_id
                        and existing.ticket_id != ticket_id
                        and existing.lock_state == "held"
                        and existing.scope_key == req.scope_key
                        and locks_conflict(existing.operation, req.operation)
                    ):
                        conflicting_tickets.add(existing.ticket_id)
                        conflicting_scopes.add(req.scope_key)

            target_state: LockState = "declared" if conflicting_tickets else "held"
            for req in deduped:
                key = (repo_id, ticket_id, req.scope_kind, req.scope_key)
                existing_own = self._locks.get(key)
                if conflicting_tickets and existing_own is not None and existing_own.lock_state == "held":
                    continue
                # Never downgrade an already-held write lock to read_guard on the same ticket.
                effective_op = req.operation
                if (
                    existing_own is not None
                    and existing_own.lock_state == "held"
                    and existing_own.operation in WRITE_LOCK_OPERATIONS
                    and req.operation == "read_guard"
                ):
                    effective_op = existing_own.operation
                self._locks[key] = DeltaLockRecord(
                    repo_id=repo_id,
                    ticket_id=ticket_id,
                    scope_kind=req.scope_kind,
                    scope_key=req.scope_key,
                    operation=effective_op,
                    lock_state=target_state,
                    updated_at=now,
                )
            return LockAcquireResult(
                acquired=not conflicting_tickets,
                conflicting_ticket_ids=tuple(sorted(conflicting_tickets)),
                conflicting_scope_keys=tuple(sorted(conflicting_scopes)),
            )

    async def release_locks(self, repo_id: int, ticket_id: int) -> int:
        now = _utc_now()
        updated = 0
        async with self._guard:
            for key, record in list(self._locks.items()):
                if record.repo_id == repo_id and record.ticket_id == ticket_id and record.lock_state != "released":
                    self._locks[key] = replace(record, lock_state="released", updated_at=now)
                    updated += 1
        return updated

    async def list_active_locks(self, repo_id: int) -> list[DeltaLockRecord]:
        async with self._guard:
            return [
                record
                for record in self._locks.values()
                if record.repo_id == repo_id and record.lock_state in ("declared", "held")
            ]

    async def record_ticket_approval(
        self,
        ticket_id: int,
        *,
        approved_contract_hash: str,
        approved_by: str,
        approved_at: datetime | None = None,
    ) -> None:
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise KeyError(f"Ticket {ticket_id} not found.")
            stamp = approved_at or _utc_now()
            self._tickets[ticket_id] = replace(
                ticket,
                approved_contract_hash=approved_contract_hash.strip().lower(),
                approved_by=approved_by,
                approved_at=stamp,
                updated_at=stamp,
            )

    async def update_ticket_state(self, ticket_id: int, state: TicketState) -> None:
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise KeyError(f"Ticket {ticket_id} not found.")
            self._tickets[ticket_id] = replace(ticket, state=state, updated_at=_utc_now())

    async def append_audit_event(
        self,
        *,
        ticket_id: int | None,
        actor: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        async with self._guard:
            next_id = len(self._audit_events) + 1
            self._audit_events.append(
                AuditEventRecord(
                    id=next_id,
                    ticket_id=ticket_id,
                    actor=actor,
                    event_type=event_type,
                    payload=dict(payload or {}),
                )
            )

    async def find_waiting_ticket_by_pr(
        self,
        repo_id: int,
        pr_number: int,
        *,
        head_sha: str | None = None,
    ) -> tuple[int, str] | None:
        async with self._guard:
            matches = [
                ticket
                for ticket in self._tickets.values()
                if (
                    ticket.repo_id == repo_id
                    and ticket.pr_number == pr_number
                    and ticket.state == "awaiting_spec_approval"
                    and ticket.approved_contract_hash
                )
            ]
            if not matches:
                return None
            matches.sort(key=lambda t: (t.updated_at, t.id), reverse=True)
            chosen = matches[0]
            pinned_sha = chosen.draft_head_sha or chosen.base_commit_sha
            if (
                head_sha is not None
                and pinned_sha is not None
                and pinned_sha.strip().lower() != head_sha.strip().lower()
            ):
                return None
            return (chosen.id, str(chosen.approved_contract_hash))

    async def list_repos(self) -> list[RepoRecord]:
        async with self._guard:
            return sorted(self._repos.values(), key=lambda r: r.id)

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        async with self._guard:
            return self._repos.get(repo_id)

    async def create_ticket(
        self,
        *,
        repo_id: int,
        title: str,
        body: str,
        mode: TicketMode,
        priority: int = 100,
        ticket_id: int | None = None,
        parent_ticket_id: int | None = None,
        external_forge: str | None = None,
        external_issue_id: str | None = None,
    ) -> TicketRecord:
        now = _utc_now()
        async with self._guard:
            if self._repos and repo_id not in self._repos:
                raise KeyError(f"Repository {repo_id} not found.")
            if parent_ticket_id is not None and parent_ticket_id not in self._tickets:
                raise KeyError(f"Parent ticket {parent_ticket_id} not found.")
            if ticket_id is None:
                assigned_id = max(self._tickets, default=0) + 1
            else:
                if ticket_id in self._tickets:
                    raise ValueError(f"Ticket {ticket_id} already exists.")
                assigned_id = ticket_id
            rec = TicketRecord(
                id=assigned_id,
                repo_id=repo_id,
                parent_ticket_id=parent_ticket_id,
                external_forge=external_forge,
                external_issue_id=external_issue_id,
                title=title,
                body=body,
                mode=mode,
                state="queued",
                priority=priority,
                created_at=now,
                updated_at=now,
            )
            self._tickets[assigned_id] = rec
            return rec

    async def fetch_ticket(self, ticket_id: int) -> TicketRecord | None:
        async with self._guard:
            return self._tickets.get(ticket_id)

    async def fetch_tickets_by_ids(self, ticket_ids: Sequence[int]) -> list[TicketRecord]:
        wanted = set(ticket_ids)
        if not wanted:
            return []
        async with self._guard:
            return [t for tid, t in self._tickets.items() if tid in wanted]

    async def list_recent_tickets_for_metrics(
        self,
        *,
        repo_id: int | None = None,
        limit: int = 1000,
    ) -> list[TicketRecord]:
        async with self._guard:
            items = [
                t
                for t in self._tickets.values()
                if t.state != "cancelled" and (repo_id is None or t.repo_id == repo_id)
            ]
            items.sort(key=lambda t: (t.updated_at, t.id), reverse=True)
            return items[:limit]

    async def claim_ticket_approval(
        self,
        ticket_id: int,
        *,
        expected_contract_hash: str,
        approved_by: str,
        approved_at: datetime | None = None,
    ) -> bool:
        normalized = expected_contract_hash.strip().lower()
        stamp = approved_at or _utc_now()
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None or ticket.state != "awaiting_spec_approval":
                return False
            recorded = (ticket.approved_contract_hash or "").strip().lower()
            if recorded != normalized:
                return False
            self._tickets[ticket_id] = replace(
                ticket,
                state="waiting_lock",
                approved_contract_hash=normalized,
                approved_by=approved_by,
                approved_at=stamp,
                updated_at=stamp,
            )
            return True

    async def release_ticket_approval_claim(
        self,
        ticket_id: int,
        *,
        expected_approved_by: str,
        restore_approved_by: str | None = None,
        restore_approved_at: datetime | None = None,
    ) -> bool:
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None or ticket.state != "waiting_lock" or ticket.approved_by != expected_approved_by:
                return False
            self._tickets[ticket_id] = replace(
                ticket,
                state="awaiting_spec_approval",
                approved_by=restore_approved_by,
                approved_at=restore_approved_at,
                updated_at=_utc_now(),
            )
            return True

    async def list_tickets(
        self,
        *,
        repo_id: int | None = None,
        state: TicketState | None = None,
        mode: TicketMode | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[TicketRecord], int]:
        needle = (query or "").strip().lower()
        async with self._guard:
            filtered = [
                t
                for t in self._tickets.values()
                if (repo_id is None or t.repo_id == repo_id)
                and (state is None or t.state == state)
                and (mode is None or t.mode == mode)
                and (
                    not needle
                    or needle in t.title.lower()
                    or needle in t.body.lower()
                    or needle in str(t.id)
                    or (t.dlt_id is not None and needle in t.dlt_id.lower())
                    or (t.exp_id is not None and needle in t.exp_id.lower())
                    or (t.branch_name is not None and needle in t.branch_name.lower())
                )
            ]
            filtered.sort(key=lambda t: (t.priority, -t.updated_at.timestamp(), -t.id))
            total = len(filtered)
            return filtered[offset : offset + limit], total

    async def count_tickets_by_state(self, *, repo_id: int | None = None) -> dict[str, int]:
        counts: dict[str, int] = dict.fromkeys(ALL_TICKET_STATES, 0)
        async with self._guard:
            for t in self._tickets.values():
                if repo_id is None or t.repo_id == repo_id:
                    counts[t.state] = counts.get(t.state, 0) + 1
        return counts

    async def list_child_tickets(self, parent_ticket_id: int) -> list[TicketRecord]:
        async with self._guard:
            children = [t for t in self._tickets.values() if t.parent_ticket_id == parent_ticket_id]
            children.sort(key=lambda t: t.id)
            return children

    async def retry_ticket(self, ticket_id: int) -> TicketRecord:
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise KeyError(f"Ticket {ticket_id} not found.")
            if ticket.state not in RETRYABLE_TICKET_STATES:
                raise ValueError(f"Ticket {ticket_id} in state '{ticket.state}' cannot be retried.")
            updated = replace(ticket, state="queued", attempts=ticket.attempts + 1, updated_at=_utc_now())
            self._tickets[ticket_id] = updated
            return updated

    async def update_ticket_flags(
        self,
        ticket_id: int,
        *,
        missed_conflict: bool | None = None,
        reverted: bool | None = None,
    ) -> TicketRecord:
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise KeyError(f"Ticket {ticket_id} not found.")
            next_reverted = ticket.reverted if reverted is None else reverted
            if next_reverted and ticket.state != "merged":
                raise ValueError("Only merged tickets can be flagged as reverted.")
            next_missed = ticket.missed_conflict if missed_conflict is None else missed_conflict
            updated = replace(
                ticket,
                missed_conflict=next_missed,
                reverted=next_reverted,
                updated_at=_utc_now(),
            )
            self._tickets[ticket_id] = updated
            return updated

    async def list_ticket_locks(self, ticket_id: int, *, active_only: bool = False) -> list[DeltaLockRecord]:
        async with self._guard:
            items = [
                rec
                for rec in self._locks.values()
                if rec.ticket_id == ticket_id and (not active_only or rec.lock_state in ("declared", "held"))
            ]
            items.sort(key=lambda r: (r.lock_state, r.scope_kind, r.scope_key))
            return items

    async def list_all_active_locks(self, *, repo_id: int | None = None) -> list[DeltaLockRecord]:
        async with self._guard:
            items = [
                rec
                for rec in self._locks.values()
                if rec.lock_state in ("declared", "held") and (repo_id is None or rec.repo_id == repo_id)
            ]
            items.sort(key=lambda r: (r.repo_id, r.ticket_id, r.scope_kind, r.scope_key))
            return items

    async def list_worker_runs(
        self,
        *,
        ticket_id: int | None = None,
        active_only: bool = False,
        limit: int = 100,
    ) -> list[WorkerRunRecord]:
        async with self._guard:
            items = [
                run
                for run in self._worker_runs
                if (ticket_id is None or run.ticket_id == ticket_id) and (not active_only or run.finished_at is None)
            ]
            items.sort(key=lambda r: (r.started_at, r.id), reverse=True)
            return items[:limit]

    async def summarize_worker_runs_by_ticket(
        self,
        ticket_ids: Sequence[int],
    ) -> dict[int, tuple[int, float]]:
        wanted = set(ticket_ids)
        if not wanted:
            return {}
        totals: dict[int, list[float]] = {tid: [0.0, 0.0] for tid in wanted}
        async with self._guard:
            for run in self._worker_runs:
                if run.ticket_id not in wanted:
                    continue
                bucket = totals[run.ticket_id]
                bucket[0] += float((run.input_tokens or 0) + (run.output_tokens or 0))
                if run.finished_at is not None and run.started_at is not None:
                    delta = (run.finished_at - run.started_at).total_seconds()
                    if delta > 0.0:
                        bucket[1] += delta
        return {tid: (int(vals[0]), vals[1]) for tid, vals in totals.items()}

    async def list_wave_batches(
        self,
        *,
        repo_id: int | None = None,
        state: WaveBatchState | None = None,
        limit: int = 50,
    ) -> list[WaveBatchRecord]:
        async with self._guard:
            items = [
                wb
                for wb in self._wave_batches
                if (repo_id is None or wb.repo_id == repo_id) and (state is None or wb.state == state)
            ]
            items.sort(key=lambda b: (b.created_at, b.id), reverse=True)
            return items[:limit]

    async def list_audit_events(
        self,
        *,
        ticket_id: int | None = None,
        actor: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[AuditEventRecord], int]:
        actor_filter = (actor or "").strip().lower()
        type_filter = (event_type or "").strip().lower()
        async with self._guard:
            items = [
                ev
                for ev in self._audit_events
                if (ticket_id is None or ev.ticket_id == ticket_id)
                and (not actor_filter or actor_filter in ev.actor.lower())
                and (not type_filter or type_filter in ev.event_type.lower())
            ]
            items.sort(key=lambda e: (e.created_at, e.id or 0), reverse=True)
            total = len(items)
            return items[offset : offset + limit], total


_LOCK_LOOKUP_CHUNK_SIZE = 10_000
_LOCK_UPSERT_CHUNK_SIZE = 5_000


class PostgresFactoryStateStore:
    """PostgreSQL implementation backed by SQLModel models, SQLAlchemy async, and Psycopg v3."""

    def __init__(
        self,
        engine: AsyncEngine | None = None,
        *,
        session_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> None:
        if engine is None and session_factory is None:
            raise ValueError("Provide either engine or session_factory.")
        self._engine = engine
        self._session_factory = session_factory

    def _open_session(self) -> AbstractAsyncContextManager[Any]:
        if self._session_factory is not None:
            return self._session_factory()
        assert self._engine is not None
        return AsyncSession(self._engine, expire_on_commit=False)

    async def register_repo(
        self,
        slug: str,
        forge: ForgeKind,
        *,
        default_branch: str = "main",
        internal_remote_url: str | None = None,
    ) -> RepoRecord:
        norm_slug = slug.strip("/").lower()
        stmt = (
            pg_insert(Repo)
            .values(
                slug=norm_slug,
                forge=forge,
                default_branch=default_branch,
                internal_remote_url=internal_remote_url,
            )
            .on_conflict_do_update(
                index_elements=["slug"],
                set_={
                    "forge": forge,
                    "default_branch": default_branch,
                    "internal_remote_url": internal_remote_url,
                },
            )
            .returning(
                col(Repo.id),
                col(Repo.slug),
                col(Repo.forge),
                col(Repo.default_branch),
                col(Repo.internal_remote_url),
                col(Repo.created_at),
            )
        )
        async with self._open_session() as session, session.begin():
            row = (await session.execute(stmt)).mappings().first()
        if row is None:
            raise RuntimeError(f"Failed to register repository '{norm_slug}'.")
        return RepoRecord(
            id=int(row["id"]),
            slug=str(row["slug"]),
            forge=cast(ForgeKind, row["forge"]),
            default_branch=str(row.get("default_branch") or default_branch),
            internal_remote_url=row.get("internal_remote_url"),
            created_at=row.get("created_at") or _utc_now(),
        )

    async def get_repo_by_forge_slug(self, forge: ForgeKind, slug: str) -> RepoRecord | None:
        norm = slug.strip("/").lower()
        stmt = (
            select(Repo)
            .where(col(Repo.forge) == forge, func.lower(col(Repo.slug)) == norm)
            .order_by(col(Repo.id).asc())
            .limit(1)
        )
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        if not rows:
            return None
        row = rows[0]
        return RepoRecord(
            id=int(row.id or 0),
            slug=str(row.slug),
            forge=cast(ForgeKind, row.forge),
            default_branch=str(row.default_branch),
            internal_remote_url=row.internal_remote_url,
            created_at=row.created_at or _utc_now(),
        )

    async def upsert_ticket(
        self,
        ticket_id: int,
        *,
        repo_id: int,
        title: str,
        body: str,
        mode: TicketMode,
        state: TicketState = "queued",
        priority: int = 100,
    ) -> TicketRecord:
        stmt = (
            pg_insert(Ticket)
            .values(
                id=ticket_id,
                repo_id=repo_id,
                title=title,
                body=body,
                mode=mode,
                state=state,
                priority=priority,
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        fetch_stmt = select(Ticket).where(col(Ticket.id) == ticket_id).limit(1)
        async with self._open_session() as session, session.begin():
            await session.execute(stmt)
            rows = (await session.execute(fetch_stmt)).scalars().all()
        if not rows:
            raise RuntimeError(f"Failed to load ticket {ticket_id} after upsert.")
        row = rows[0]
        return TicketRecord(
            id=int(row.id or ticket_id),
            repo_id=int(row.repo_id),
            title=str(row.title),
            body=str(row.body),
            mode=cast(TicketMode, row.mode),
            state=cast(TicketState, row.state),
            priority=int(row.priority),
            external_forge=cast(ForgeKind | None, row.external_forge),
            external_issue_id=row.external_issue_id,
            branch_name=row.branch_name,
            pr_number=row.pr_number,
            exp_id=row.exp_id,
            dlt_id=row.dlt_id,
            base_commit_sha=row.base_commit_sha,
            draft_head_sha=row.draft_head_sha,
            approved_contract_hash=row.approved_contract_hash,
            approved_by=row.approved_by,
            approved_at=row.approved_at,
            merged_at=row.merged_at,
            created_at=row.created_at or _utc_now(),
            updated_at=row.updated_at or _utc_now(),
        )

    async def record_draft_pr(
        self,
        ticket_id: int,
        *,
        pr_number: int,
        branch_name: str,
        draft_head_sha: str,
        dlt_id: str | None = None,
        approved_contract_hash: str | None = None,
        state: TicketState = "awaiting_spec_approval",
    ) -> None:
        values: dict[str, Any] = {
            "pr_number": pr_number,
            "branch_name": branch_name,
            "draft_head_sha": draft_head_sha.strip(),
            "state": state,
            "updated_at": func.now(),
        }
        if approved_contract_hash is not None:
            values["approved_contract_hash"] = approved_contract_hash.strip().lower()
        if dlt_id is not None:
            values["dlt_id"] = dlt_id
        stmt = update(Ticket).where(col(Ticket.id) == ticket_id).values(**values)
        async with self._open_session() as session, session.begin():
            result = cast(CursorResult[Any], await session.execute(stmt))
        if int(result.rowcount or 0) == 0:
            raise KeyError(f"Ticket {ticket_id} not found.")

    async def record_ticket_pr_closed(
        self,
        repo_id: int,
        pr_number: int,
        *,
        merged: bool,
    ) -> list[int]:
        target_state: TicketState = "merged" if merged else "cancelled"
        async with self._open_session() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": f"eidos-factory:delta_locks:{repo_id}"},
            )
            find_stmt = select(col(Ticket.id)).where(
                col(Ticket.repo_id) == repo_id,
                col(Ticket.pr_number) == pr_number,
                col(Ticket.state).not_in(("merged", "cancelled")),
            )
            rows = (await session.execute(find_stmt)).mappings().all()
            ticket_ids = sorted({int(row["id"]) for row in rows})
            if not ticket_ids:
                return []
            values: dict[str, Any] = {"state": target_state, "updated_at": func.now()}
            if merged:
                values["merged_at"] = func.now()
            await session.execute(update(Ticket).where(col(Ticket.id).in_(ticket_ids)).values(**values))
            await session.execute(
                update(DeltaLock)
                .where(
                    col(DeltaLock.repo_id) == repo_id,
                    col(DeltaLock.ticket_id).in_(ticket_ids),
                    col(DeltaLock.lock_state).in_(("declared", "held")),
                )
                .values(lock_state="released", updated_at=func.now())
            )
            return ticket_ids

    async def record_worker_run(
        self,
        *,
        ticket_id: int,
        stage: str,
        provider: str,
        model: str,
        harness: str,
        exit_code: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        patch_sha256: str | None = None,
        artifact_uri: str | None = None,
        sandbox_name: str | None = None,
    ) -> int:
        stmt = (
            pg_insert(WorkerRun)
            .values(
                ticket_id=ticket_id,
                stage=stage,
                provider=provider,
                model=model,
                harness=harness,
                sandbox_name=sandbox_name,
                exit_code=exit_code,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                patch_sha256=patch_sha256,
                artifact_uri=artifact_uri,
                finished_at=func.now(),
            )
            .returning(col(WorkerRun.id))
        )
        async with self._open_session() as session, session.begin():
            row_id = (await session.execute(stmt)).scalar_one()
        return int(row_id)

    async def record_wave_batch(
        self,
        *,
        repo_id: int,
        wave_branch: str,
        state: str,
        ticket_ids: Sequence[int],
    ) -> int:
        stmt = (
            pg_insert(WaveBatch)
            .values(
                repo_id=repo_id,
                wave_branch=wave_branch,
                state=state,
                ticket_ids=[int(t) for t in ticket_ids],
            )
            .returning(col(WaveBatch.id))
        )
        async with self._open_session() as session, session.begin():
            batch_id = (await session.execute(stmt)).scalar_one()
        return int(batch_id)

    async def save_staged_artifact_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        spec_id: str | None,
        delta_path: str | None,
        spec_verified: bool,
        payload: Mapping[str, Any],
    ) -> None:
        digest = patch_sha256.strip().lower()
        stmt = (
            pg_insert(StagedArtifact)
            .values(
                patch_sha256=digest,
                repo_id=repo_id,
                ticket_id=ticket_id,
                pr_number=pr_number,
                branch=branch,
                base_head_sha=base_head_sha,
                spec_id=spec_id,
                delta_path=delta_path,
                spec_verified=spec_verified,
                payload=dict(payload),
            )
            .on_conflict_do_nothing(index_elements=["patch_sha256"])
        )
        async with self._open_session() as session, session.begin():
            await session.execute(stmt)

    async def load_staged_artifact_row(self, patch_sha256: str) -> dict[str, Any] | None:
        digest = patch_sha256.strip().lower()
        stmt = select(col(StagedArtifact.payload)).where(col(StagedArtifact.patch_sha256) == digest).limit(1)
        async with self._open_session() as session:
            row = (await session.execute(stmt)).mappings().first()
        if row is None or not isinstance(row.get("payload"), dict):
            return None
        return dict(row["payload"])

    async def save_staged_review_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        approved: bool,
        reason: str,
    ) -> None:
        digest = patch_sha256.strip().lower()
        conditions = [
            col(StagedArtifact.patch_sha256) == digest,
            col(StagedArtifact.repo_id) == repo_id,
            col(StagedArtifact.ticket_id) == ticket_id,
            col(StagedArtifact.spec_id).is_(None) if spec_id is None else col(StagedArtifact.spec_id) == spec_id,
            col(StagedArtifact.pr_number).is_(None)
            if pr_number is None
            else col(StagedArtifact.pr_number) == pr_number,
        ]
        stmt = (
            update(StagedArtifact)
            .where(*conditions)
            .values(review_approved=approved, review_reason=reason[:300], updated_at=func.now())
        )
        async with self._open_session() as session, session.begin():
            result = cast(CursorResult[Any], await session.execute(stmt))
        if int(result.rowcount or 0) == 0:
            raise KeyError(f"Staged artifact '{digest}' not found or metadata mismatch.")

    async def load_staged_review_row(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
    ) -> bool:
        digest = patch_sha256.strip().lower()
        conditions = [
            col(StagedArtifact.patch_sha256) == digest,
            col(StagedArtifact.repo_id) == repo_id,
            col(StagedArtifact.ticket_id) == ticket_id,
            col(StagedArtifact.spec_id).is_(None) if spec_id is None else col(StagedArtifact.spec_id) == spec_id,
            col(StagedArtifact.pr_number).is_(None)
            if pr_number is None
            else col(StagedArtifact.pr_number) == pr_number,
            col(StagedArtifact.review_approved).is_(True),
        ]
        stmt = select(col(StagedArtifact.review_approved)).where(*conditions).limit(1)
        async with self._open_session() as session:
            row = (await session.execute(stmt)).mappings().first()
        return row is not None and row.get("review_approved") is True

    async def allocate_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int) -> int:
        _validate_spec_seq_args(prefix, year)
        stmt = (
            pg_insert(SpecAllocation)
            .values(repo_id=repo_id, prefix=prefix, year=year, last_seq=1)
            .on_conflict_do_update(
                index_elements=["repo_id", "prefix", "year"],
                set_={"last_seq": col(SpecAllocation.last_seq) + 1},
            )
            .returning(col(SpecAllocation.last_seq))
        )
        async with self._open_session() as session, session.begin():
            result = await session.execute(stmt)
            seq = result.scalar_one()
        return int(seq)

    async def advance_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int, min_seq: int) -> int:
        _validate_spec_seq_args(prefix, year, min_seq=min_seq)
        base_insert = pg_insert(SpecAllocation).values(repo_id=repo_id, prefix=prefix, year=year, last_seq=min_seq)
        stmt = base_insert.on_conflict_do_update(
            index_elements=["repo_id", "prefix", "year"],
            set_={"last_seq": func.greatest(col(SpecAllocation.last_seq), base_insert.excluded.last_seq)},
        ).returning(col(SpecAllocation.last_seq))
        async with self._open_session() as session, session.begin():
            result = await session.execute(stmt)
            seq = result.scalar_one()
        return int(seq)

    async def try_acquire_locks(
        self,
        repo_id: int,
        ticket_id: int,
        locks: Sequence[LockRequest],
    ) -> LockAcquireResult:
        deduped = _deduplicate_lock_requests(locks)
        if not deduped:
            return LockAcquireResult(acquired=True)
        write_keys = {req.scope_key for req in deduped if req.operation in WRITE_LOCK_OPERATIONS}
        all_keys = sorted({req.scope_key for req in deduped})
        async with self._open_session() as session, session.begin():
            # Domain-separated advisory lock per repository prevents deadlocks on overlapping lock sets.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": f"eidos-factory:delta_locks:{repo_id}"},
            )
            conflicting_tickets: set[int] = set()
            conflicting_scopes: set[str] = set()
            for key_chunk in batched(all_keys, _LOCK_LOOKUP_CHUNK_SIZE, strict=False):
                existing_stmt = select(
                    col(DeltaLock.ticket_id),
                    col(DeltaLock.scope_key),
                    col(DeltaLock.operation),
                ).where(
                    col(DeltaLock.repo_id) == repo_id,
                    col(DeltaLock.ticket_id) != ticket_id,
                    col(DeltaLock.lock_state) == "held",
                    col(DeltaLock.scope_key).in_(key_chunk),
                )
                rows = (await session.execute(existing_stmt)).mappings().all()
                for row in rows:
                    scope_key = str(row["scope_key"])
                    existing_op = str(row["operation"])
                    if scope_key in write_keys or existing_op in WRITE_LOCK_OPERATIONS:
                        conflicting_tickets.add(int(row["ticket_id"]))
                        conflicting_scopes.add(scope_key)

            target_state: LockState = "declared" if conflicting_tickets else "held"
            for req_chunk in batched(deduped, _LOCK_UPSERT_CHUNK_SIZE, strict=False):
                upsert_stmt = pg_insert(DeltaLock).values(
                    [
                        {
                            "repo_id": repo_id,
                            "ticket_id": ticket_id,
                            "scope_kind": req.scope_kind,
                            "scope_key": req.scope_key,
                            "operation": req.operation,
                            "lock_state": target_state,
                        }
                        for req in req_chunk
                    ]
                )
                # Preserve existing write lock operation when re-acquiring a held lock as read_guard.
                safe_operation = case(
                    (
                        and_(
                            col(DeltaLock.lock_state) == "held",
                            col(DeltaLock.operation) != "read_guard",
                            upsert_stmt.excluded.operation == "read_guard",
                        ),
                        col(DeltaLock.operation),
                    ),
                    else_=upsert_stmt.excluded.operation,
                )
                upsert_stmt = upsert_stmt.on_conflict_do_update(
                    index_elements=["repo_id", "ticket_id", "scope_kind", "scope_key"],
                    set_={
                        "operation": safe_operation,
                        "lock_state": upsert_stmt.excluded.lock_state,
                        "updated_at": func.now(),
                    },
                    where=not_(
                        and_(
                            col(DeltaLock.lock_state) == "held",
                            upsert_stmt.excluded.lock_state == "declared",
                        )
                    ),
                )
                await session.execute(upsert_stmt)

            return LockAcquireResult(
                acquired=not conflicting_tickets,
                conflicting_ticket_ids=tuple(sorted(conflicting_tickets)),
                conflicting_scope_keys=tuple(sorted(conflicting_scopes)),
            )

    async def release_locks(self, repo_id: int, ticket_id: int) -> int:
        stmt = (
            update(DeltaLock)
            .where(
                col(DeltaLock.repo_id) == repo_id,
                col(DeltaLock.ticket_id) == ticket_id,
                col(DeltaLock.lock_state).in_(("declared", "held")),
            )
            .values(lock_state="released", updated_at=func.now())
        )
        async with self._open_session() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": f"eidos-factory:delta_locks:{repo_id}"},
            )
            result = cast(CursorResult[Any], await session.execute(stmt))
        return int(result.rowcount or 0)

    async def list_active_locks(self, repo_id: int) -> list[DeltaLockRecord]:
        stmt = (
            select(DeltaLock)
            .where(
                col(DeltaLock.repo_id) == repo_id,
                col(DeltaLock.lock_state).in_(("declared", "held")),
            )
            .order_by(col(DeltaLock.ticket_id), col(DeltaLock.scope_kind), col(DeltaLock.scope_key))
        )
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_lock_model_to_record(row) for row in rows]

    async def record_ticket_approval(
        self,
        ticket_id: int,
        *,
        approved_contract_hash: str,
        approved_by: str,
        approved_at: datetime | None = None,
    ) -> None:
        stamp = approved_at or _utc_now()
        stmt = (
            update(Ticket)
            .where(col(Ticket.id) == ticket_id)
            .values(
                approved_contract_hash=approved_contract_hash.strip().lower(),
                approved_by=approved_by,
                approved_at=stamp,
                updated_at=func.now(),
            )
        )
        async with self._open_session() as session, session.begin():
            result = cast(CursorResult[Any], await session.execute(stmt))
        if int(result.rowcount or 0) == 0:
            raise KeyError(f"Ticket {ticket_id} not found.")

    async def update_ticket_state(self, ticket_id: int, state: TicketState) -> None:
        stmt = update(Ticket).where(col(Ticket.id) == ticket_id).values(state=state, updated_at=func.now())
        async with self._open_session() as session, session.begin():
            result = cast(CursorResult[Any], await session.execute(stmt))
        if int(result.rowcount or 0) == 0:
            raise KeyError(f"Ticket {ticket_id} not found.")

    async def append_audit_event(
        self,
        *,
        ticket_id: int | None,
        actor: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        event = AuditEvent(
            ticket_id=ticket_id,
            actor=actor,
            event_type=event_type,
            payload=dict(payload or {}),
        )
        async with self._open_session() as session, session.begin():
            session.add(event)

    async def find_waiting_ticket_by_pr(
        self,
        repo_id: int,
        pr_number: int,
        *,
        head_sha: str | None = None,
    ) -> tuple[int, str] | None:
        stmt = (
            select(
                col(Ticket.id),
                col(Ticket.approved_contract_hash),
                col(Ticket.draft_head_sha),
                col(Ticket.base_commit_sha),
            )
            .where(
                col(Ticket.repo_id) == repo_id,
                col(Ticket.pr_number) == pr_number,
                col(Ticket.state) == "awaiting_spec_approval",
                col(Ticket.approved_contract_hash).is_not(None),
            )
            .order_by(col(Ticket.updated_at).desc(), col(Ticket.id).desc())
            .limit(1)
        )
        async with self._open_session() as session:
            row = (await session.execute(stmt)).mappings().first()
        if row is None or not row["approved_contract_hash"]:
            return None
        pinned_sha = row.get("draft_head_sha") or row.get("base_commit_sha")
        if (
            head_sha is not None
            and pinned_sha is not None
            and str(pinned_sha).strip().lower() != head_sha.strip().lower()
        ):
            return None
        return (int(row["id"]), str(row["approved_contract_hash"]))

    async def list_repos(self) -> list[RepoRecord]:
        stmt = select(Repo).order_by(col(Repo.id))
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_repo_model_to_record(row) for row in rows]

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        stmt = select(Repo).where(col(Repo.id) == repo_id).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return _repo_model_to_record(rows[0]) if rows else None

    async def create_ticket(
        self,
        *,
        repo_id: int,
        title: str,
        body: str,
        mode: TicketMode,
        priority: int = 100,
        ticket_id: int | None = None,
        parent_ticket_id: int | None = None,
        external_forge: str | None = None,
        external_issue_id: str | None = None,
    ) -> TicketRecord:
        values: dict[str, Any] = {
            "repo_id": repo_id,
            "parent_ticket_id": parent_ticket_id,
            "external_forge": external_forge,
            "external_issue_id": external_issue_id,
            "title": title,
            "body": body,
            "mode": mode,
            "state": "queued",
            "priority": priority,
        }
        if ticket_id is not None:
            values["id"] = ticket_id
        stmt = pg_insert(Ticket).values(**values).returning(Ticket)
        try:
            async with self._open_session() as session, session.begin():
                row = (await session.execute(stmt)).scalars().all()[0]
        except IntegrityError as exc:
            orig = getattr(exc, "orig", None)
            sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
            msg = str(orig or exc).lower()
            if sqlstate == "23503" or "foreign key" in msg:
                raise KeyError(f"Referenced repository or parent ticket does not exist for repo_id={repo_id}.") from exc
            if sqlstate == "23505" or "unique" in msg or "duplicate key" in msg:
                raise ValueError(f"Ticket {ticket_id or ''} already exists.") from exc
            raise
        return _ticket_model_to_record(row)

    async def fetch_ticket(self, ticket_id: int) -> TicketRecord | None:
        stmt = select(Ticket).where(col(Ticket.id) == ticket_id).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return _ticket_model_to_record(rows[0]) if rows else None

    async def fetch_tickets_by_ids(self, ticket_ids: Sequence[int]) -> list[TicketRecord]:
        unique_ids = sorted({tid for tid in ticket_ids if 1 <= tid <= _MAX_BIGINT})
        if not unique_ids:
            return []
        results: list[TicketRecord] = []
        async with self._open_session() as session:
            for id_chunk in batched(unique_ids, _LOCK_LOOKUP_CHUNK_SIZE, strict=False):
                stmt = select(Ticket).where(col(Ticket.id).in_(id_chunk))
                rows = (await session.execute(stmt)).scalars().all()
                results.extend(_ticket_model_to_record(row) for row in rows)
        return results

    async def list_recent_tickets_for_metrics(
        self,
        *,
        repo_id: int | None = None,
        limit: int = 1000,
    ) -> list[TicketRecord]:
        stmt = select(Ticket).where(col(Ticket.state) != "cancelled")
        if repo_id is not None:
            stmt = stmt.where(col(Ticket.repo_id) == repo_id)
        stmt = stmt.order_by(col(Ticket.updated_at).desc(), col(Ticket.id).desc()).limit(limit)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_ticket_model_to_record(row) for row in rows]

    async def claim_ticket_approval(
        self,
        ticket_id: int,
        *,
        expected_contract_hash: str,
        approved_by: str,
        approved_at: datetime | None = None,
    ) -> bool:
        normalized = expected_contract_hash.strip().lower()
        stamp = approved_at or _utc_now()
        stmt = (
            update(Ticket)
            .where(
                col(Ticket.id) == ticket_id,
                col(Ticket.state) == "awaiting_spec_approval",
                func.lower(col(Ticket.approved_contract_hash)) == normalized,
            )
            .values(
                state="waiting_lock",
                approved_contract_hash=normalized,
                approved_by=approved_by,
                approved_at=stamp,
                updated_at=func.now(),
            )
        )
        async with self._open_session() as session, session.begin():
            result = cast(CursorResult[Any], await session.execute(stmt))
        return int(result.rowcount or 0) > 0

    async def release_ticket_approval_claim(
        self,
        ticket_id: int,
        *,
        expected_approved_by: str,
        restore_approved_by: str | None = None,
        restore_approved_at: datetime | None = None,
    ) -> bool:
        stmt = (
            update(Ticket)
            .where(
                col(Ticket.id) == ticket_id,
                col(Ticket.state) == "waiting_lock",
                col(Ticket.approved_by) == expected_approved_by,
            )
            .values(
                state="awaiting_spec_approval",
                approved_by=restore_approved_by,
                approved_at=restore_approved_at,
                updated_at=func.now(),
            )
        )
        async with self._open_session() as session, session.begin():
            result = cast(CursorResult[Any], await session.execute(stmt))
        return int(result.rowcount or 0) > 0

    async def list_tickets(
        self,
        *,
        repo_id: int | None = None,
        state: TicketState | None = None,
        mode: TicketMode | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[TicketRecord], int]:
        conditions: list[Any] = []
        if repo_id is not None:
            conditions.append(col(Ticket.repo_id) == repo_id)
        if state is not None:
            conditions.append(col(Ticket.state) == state)
        if mode is not None:
            conditions.append(col(Ticket.mode) == mode)
        needle = (query or "").strip()
        if needle:
            pattern = f"%{_escape_ilike(needle)}%"
            search_clauses: list[Any] = [
                col(Ticket.title).ilike(pattern, escape="\\"),
                col(Ticket.body).ilike(pattern, escape="\\"),
                col(Ticket.dlt_id).ilike(pattern, escape="\\"),
                col(Ticket.exp_id).ilike(pattern, escape="\\"),
                col(Ticket.branch_name).ilike(pattern, escape="\\"),
            ]
            if needle.isascii() and needle.isdigit():
                parsed_id = int(needle)
                if 1 <= parsed_id <= _MAX_BIGINT:
                    search_clauses.append(col(Ticket.id) == parsed_id)
            conditions.append(or_(*search_clauses))
        count_stmt = select(func.count()).select_from(Ticket)
        data_stmt = select(Ticket)
        if conditions:
            count_stmt = count_stmt.where(*conditions)
            data_stmt = data_stmt.where(*conditions)
        data_stmt = (
            data_stmt.order_by(col(Ticket.priority), col(Ticket.updated_at).desc(), col(Ticket.id).desc())
            .limit(limit)
            .offset(offset)
        )
        async with self._open_session() as session:
            total = int((await session.execute(count_stmt)).scalar_one() or 0)
            rows = (await session.execute(data_stmt)).scalars().all()
        return [_ticket_model_to_record(row) for row in rows], total

    async def count_tickets_by_state(self, *, repo_id: int | None = None) -> dict[str, int]:
        counts: dict[str, int] = dict.fromkeys(ALL_TICKET_STATES, 0)
        stmt = select(col(Ticket.state), func.count().label("cnt")).group_by(col(Ticket.state))
        if repo_id is not None:
            stmt = stmt.where(col(Ticket.repo_id) == repo_id)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).mappings().all()
        for row in rows:
            counts[str(row["state"])] = int(row["cnt"])
        return counts

    async def list_child_tickets(self, parent_ticket_id: int) -> list[TicketRecord]:
        stmt = select(Ticket).where(col(Ticket.parent_ticket_id) == parent_ticket_id).order_by(col(Ticket.id))
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_ticket_model_to_record(row) for row in rows]

    async def retry_ticket(self, ticket_id: int) -> TicketRecord:
        stmt = (
            update(Ticket)
            .where(
                col(Ticket.id) == ticket_id,
                col(Ticket.state).in_(tuple(RETRYABLE_TICKET_STATES)),
            )
            .values(state="queued", attempts=col(Ticket.attempts) + 1, updated_at=func.now())
            .returning(Ticket)
        )
        async with self._open_session() as session, session.begin():
            rows = (await session.execute(stmt)).scalars().all()
            if rows:
                return _ticket_model_to_record(rows[0])
            exists_rows = (
                (await session.execute(select(Ticket).where(col(Ticket.id) == ticket_id).limit(1))).scalars().all()
            )
        if not exists_rows:
            raise KeyError(f"Ticket {ticket_id} not found.")
        raise ValueError(f"Ticket {ticket_id} in state '{exists_rows[0].state}' cannot be retried.")

    async def update_ticket_flags(
        self,
        ticket_id: int,
        *,
        missed_conflict: bool | None = None,
        reverted: bool | None = None,
    ) -> TicketRecord:
        update_values: dict[str, Any] = {"updated_at": func.now()}
        if missed_conflict is not None:
            update_values["missed_conflict"] = missed_conflict
        if reverted is not None:
            update_values["reverted"] = reverted

        where_clauses: list[Any] = [col(Ticket.id) == ticket_id]
        if reverted is True:
            where_clauses.append(col(Ticket.state) == "merged")

        async with self._open_session() as session, session.begin():
            if len(update_values) == 1:
                existing_rows = (
                    (await session.execute(select(Ticket).where(col(Ticket.id) == ticket_id).limit(1))).scalars().all()
                )
                if not existing_rows:
                    raise KeyError(f"Ticket {ticket_id} not found.")
                return _ticket_model_to_record(existing_rows[0])

            upd = update(Ticket).where(*where_clauses).values(**update_values).returning(Ticket)
            updated_rows = (await session.execute(upd)).scalars().all()
            if updated_rows:
                return _ticket_model_to_record(updated_rows[0])
            exists_rows = (
                (await session.execute(select(Ticket).where(col(Ticket.id) == ticket_id).limit(1))).scalars().all()
            )
        if not exists_rows:
            raise KeyError(f"Ticket {ticket_id} not found.")
        raise ValueError("Only merged tickets can be flagged as reverted.")

    async def list_ticket_locks(self, ticket_id: int, *, active_only: bool = False) -> list[DeltaLockRecord]:
        stmt = select(DeltaLock).where(col(DeltaLock.ticket_id) == ticket_id)
        if active_only:
            stmt = stmt.where(col(DeltaLock.lock_state).in_(("declared", "held")))
        stmt = stmt.order_by(col(DeltaLock.lock_state), col(DeltaLock.scope_kind), col(DeltaLock.scope_key))
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_lock_model_to_record(row) for row in rows]

    async def list_all_active_locks(self, *, repo_id: int | None = None) -> list[DeltaLockRecord]:
        stmt = select(DeltaLock).where(col(DeltaLock.lock_state).in_(("declared", "held")))
        if repo_id is not None:
            stmt = stmt.where(col(DeltaLock.repo_id) == repo_id)
        stmt = stmt.order_by(
            col(DeltaLock.repo_id),
            col(DeltaLock.ticket_id),
            col(DeltaLock.scope_kind),
            col(DeltaLock.scope_key),
        )
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_lock_model_to_record(row) for row in rows]

    async def list_worker_runs(
        self,
        *,
        ticket_id: int | None = None,
        active_only: bool = False,
        limit: int = 100,
    ) -> list[WorkerRunRecord]:
        stmt = select(WorkerRun)
        if ticket_id is not None:
            stmt = stmt.where(col(WorkerRun.ticket_id) == ticket_id)
        if active_only:
            stmt = stmt.where(col(WorkerRun.finished_at).is_(None))
        stmt = stmt.order_by(col(WorkerRun.started_at).desc(), col(WorkerRun.id).desc()).limit(limit)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_worker_run_model_to_record(row) for row in rows]

    async def summarize_worker_runs_by_ticket(
        self,
        ticket_ids: Sequence[int],
    ) -> dict[int, tuple[int, float]]:
        unique_ids = sorted(set(ticket_ids))
        if not unique_ids:
            return {}
        totals: dict[int, tuple[int, float]] = {tid: (0, 0.0) for tid in unique_ids}
        async with self._open_session() as session:
            for id_chunk in batched(unique_ids, _LOCK_LOOKUP_CHUNK_SIZE, strict=False):
                stmt = (
                    select(
                        col(WorkerRun.ticket_id),
                        func.coalesce(
                            func.sum(
                                func.coalesce(col(WorkerRun.input_tokens), 0)
                                + func.coalesce(col(WorkerRun.output_tokens), 0)
                            ),
                            0,
                        ).label("total_tokens"),
                        func.coalesce(
                            func.sum(
                                func.greatest(
                                    func.extract("epoch", col(WorkerRun.finished_at) - col(WorkerRun.started_at)),
                                    0.0,
                                )
                            ),
                            0.0,
                        ).label("compute_seconds"),
                    )
                    .where(col(WorkerRun.ticket_id).in_(id_chunk))
                    .group_by(col(WorkerRun.ticket_id))
                )
                rows = (await session.execute(stmt)).mappings().all()
                for row in rows:
                    totals[int(row["ticket_id"])] = (
                        int(row["total_tokens"] or 0),
                        float(row["compute_seconds"] or 0.0),
                    )
        return totals

    async def list_wave_batches(
        self,
        *,
        repo_id: int | None = None,
        state: WaveBatchState | None = None,
        limit: int = 50,
    ) -> list[WaveBatchRecord]:
        stmt = select(WaveBatch)
        if repo_id is not None:
            stmt = stmt.where(col(WaveBatch.repo_id) == repo_id)
        if state is not None:
            stmt = stmt.where(col(WaveBatch.state) == state)
        stmt = stmt.order_by(col(WaveBatch.created_at).desc(), col(WaveBatch.id).desc()).limit(limit)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_wave_batch_model_to_record(row) for row in rows]

    async def list_audit_events(
        self,
        *,
        ticket_id: int | None = None,
        actor: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[AuditEventRecord], int]:
        conditions: list[Any] = []
        if ticket_id is not None:
            conditions.append(col(AuditEvent.ticket_id) == ticket_id)
        if actor and actor.strip():
            conditions.append(col(AuditEvent.actor).ilike(f"%{_escape_ilike(actor.strip())}%", escape="\\"))
        if event_type and event_type.strip():
            conditions.append(col(AuditEvent.event_type).ilike(f"%{_escape_ilike(event_type.strip())}%", escape="\\"))
        count_stmt = select(func.count()).select_from(AuditEvent)
        data_stmt = select(AuditEvent)
        if conditions:
            count_stmt = count_stmt.where(*conditions)
            data_stmt = data_stmt.where(*conditions)
        data_stmt = (
            data_stmt.order_by(col(AuditEvent.created_at).desc(), col(AuditEvent.id).desc()).limit(limit).offset(offset)
        )
        async with self._open_session() as session:
            total = int((await session.execute(count_stmt)).scalar_one() or 0)
            rows = (await session.execute(data_stmt)).scalars().all()
        return [_audit_model_to_record(row) for row in rows], total
