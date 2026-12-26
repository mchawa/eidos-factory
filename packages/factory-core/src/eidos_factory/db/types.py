"""Shared persistence types, immutable records, event encoding, and FactoryStateStore protocol."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast

import orjson

from eidos_factory.db.models import (
    AuditEvent,
    CircuitBreakerState,
    DeltaLock,
    Repo,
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
BreakerState = Literal["closed", "open", "half_open"]

WRITE_LOCK_OPERATIONS: frozenset[LockOperation] = frozenset({"add", "modify", "remove", "deprecate"})
_VALID_SPEC_PREFIXES: frozenset[str] = frozenset({"DLT", "EXP"})
_VALID_BREAKER_STATES: frozenset[str] = frozenset({"closed", "open", "half_open"})
_MAX_SPEC_SEQ: int = 2_147_483_646  # Keep room for subsequent allocate_spec_seq (+1) within PostgreSQL INT4.
RETRYABLE_TICKET_STATES: frozenset[TicketState] = frozenset({"failed", "blocked", "cancelled"})
_MAX_BIGINT = (1 << 63) - 1
DEFAULT_BREAKER_KEY = "global"
FACTORY_EVENTS_CHANNEL = "eidos_factory_events"
MAX_PG_NOTIFY_BYTES = 7_000
_PG_CHANNEL_RE = re.compile(r"\A[a-z][a-z0-9_]{0,62}\Z")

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


def validate_pg_channel(channel: str) -> str:
    """Validate a PostgreSQL LISTEN/NOTIFY identifier safely."""
    cleaned = channel.strip()
    if not _PG_CHANNEL_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid PostgreSQL NOTIFY channel identifier: '{channel}'.")
    return cleaned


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


def _validate_breaker_args(
    breaker_key: str, state: BreakerState, failure_rate: float
) -> tuple[str, BreakerState, float]:
    key = breaker_key.strip()
    if not key or len(key) > 128:
        raise ValueError("breaker_key must be a non-empty string (<=128 chars).")
    if state not in _VALID_BREAKER_STATES:
        raise ValueError(f"Unsupported circuit breaker state: '{state}'.")
    if isinstance(failure_rate, bool) or not isinstance(failure_rate, (int, float)):
        raise ValueError("failure_rate must be a finite float in [0.0, 1.0].")
    rate = float(failure_rate)
    if not math.isfinite(rate) or rate < 0.0 or rate > 1.0:
        raise ValueError("failure_rate must be a finite float in [0.0, 1.0].")
    return key, state, rate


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


def encode_factory_event(event: str, data: Mapping[str, Any] | None = None) -> str:
    """Encode an operational event payload safely under PostgreSQL's 8,000-byte NOTIFY limit."""
    ts = _utc_now().isoformat()
    envelope: dict[str, Any] = {"event": event, "data": dict(data or {}), "ts": ts}
    raw = orjson.dumps(envelope)
    if len(raw) <= MAX_PG_NOTIFY_BYTES:
        return raw.decode("utf-8")
    compact: dict[str, Any] = {
        "event": event,
        "data": {
            k: v
            for k, v in (data or {}).items()
            if k in ("ticket_id", "repo_id", "batch_id", "state", "actor", "breaker_key")
        },
        "truncated": True,
        "ts": ts,
    }
    return orjson.dumps(compact).decode("utf-8")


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


@dataclass(frozen=True, slots=True)
class CircuitBreakerRecord:
    """Persistent wave/dispatch circuit-breaker state row from circuit_breaker_state."""

    breaker_key: str = DEFAULT_BREAKER_KEY
    state: BreakerState = "closed"
    manual_override: bool = False
    failure_rate: float = 0.0
    reason: str | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None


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


def _circuit_breaker_model_to_record(row: CircuitBreakerState) -> CircuitBreakerRecord:
    return CircuitBreakerRecord(
        breaker_key=str(row.breaker_key),
        state=cast(BreakerState, row.state),
        manual_override=bool(row.manual_override),
        failure_rate=float(row.failure_rate),
        reason=row.reason,
        updated_by=row.updated_by,
        updated_at=row.updated_at,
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
        """Idempotently register or update a repository row in repos and return its RepoRecord."""
        ...

    async def get_repo_by_forge_slug(self, forge: ForgeKind, slug: str) -> RepoRecord | None:
        """Look up a registered repository by forge and case-insensitive owner/name slug."""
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
        """Record one sandboxed worker stage execution receipt in worker_runs."""
        ...

    async def record_wave_batch(
        self,
        *,
        repo_id: int,
        wave_branch: str,
        state: str,
        ticket_ids: Sequence[int],
    ) -> int:
        """Record a batched wave merge attempt in wave_batches."""
        ...

    async def update_wave_batch(
        self,
        batch_id: int,
        *,
        state: WaveBatchState,
        ticket_ids: Sequence[int] | None = None,
        merged: bool = False,
    ) -> WaveBatchRecord:
        """Transition an existing wave_batches row to a new state (and optional merged timestamp)."""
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
        """Persist an immutable verified patch artifact keyed by patch_sha256."""
        ...

    async def load_staged_artifact_row(self, patch_sha256: str) -> dict[str, Any] | None:
        """Load the stored JSON payload for a staged artifact by patch_sha256."""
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
        """Persist an independent review verdict bound to a staged artifact's metadata."""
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
        """Return True only when an approved review verdict matching all bound metadata exists."""
        ...

    async def allocate_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int) -> int:
        """Atomically increment and return the next sequence integer for (repo_id, prefix, year)."""
        ...

    async def advance_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int, min_seq: int) -> int:
        """Monotonically advance (repo_id, prefix, year) sequence floor to at least min_seq."""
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
        """Return (ticket_id, approved_contract_hash) for a PR awaiting Option 1 approval, or None."""
        ...

    async def list_repos(self) -> list[RepoRecord]:
        """Return all registered repositories ordered by id."""
        ...

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        """Return a single repository by id, or None if missing."""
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

    async def get_circuit_breaker(self, breaker_key: str = DEFAULT_BREAKER_KEY) -> CircuitBreakerRecord:
        """Return current persistent circuit breaker state (defaults to closed when unset)."""
        ...

    async def set_circuit_breaker(
        self,
        breaker_key: str = DEFAULT_BREAKER_KEY,
        *,
        state: BreakerState,
        manual_override: bool,
        failure_rate: float = 0.0,
        reason: str | None = None,
        updated_by: str | None = None,
    ) -> CircuitBreakerRecord:
        """Persist circuit breaker state across control-plane replicas."""
        ...

    async def is_dispatch_allowed(self, breaker_key: str = DEFAULT_BREAKER_KEY) -> bool:
        """Return True when persisted circuit breaker permits new ticket/wave dispatches."""
        ...
