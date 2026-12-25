"""Operational state store, atomic spec ID allocator, and lock repository."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import batched
from typing import Any, Literal, Protocol, cast

from sqlalchemy import and_, case, func, not_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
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

WRITE_LOCK_OPERATIONS: frozenset[LockOperation] = frozenset({"add", "modify", "remove", "deprecate"})
_VALID_SPEC_PREFIXES: frozenset[str] = frozenset({"DLT", "EXP"})
_MAX_SPEC_SEQ: int = 2_147_483_646  # Keep room for subsequent allocate_spec_seq (+1) within PostgreSQL INT4.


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
    merged_at: datetime | None = None
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class WorkerRunRecord:
    """Sandboxed worker stage execution receipt from worker_runs."""

    id: int
    ticket_id: int
    stage: str
    provider: str
    model: str
    harness: str
    exit_code: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    patch_sha256: str | None = None
    artifact_uri: str | None = None
    sandbox_name: str | None = None
    started_at: datetime = field(default_factory=_utc_now)
    finished_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class WaveBatchRecord:
    """Wave merge batch record from wave_batches."""

    id: int
    repo_id: int
    wave_branch: str
    state: str
    ticket_ids: tuple[int, ...]
    created_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class AuditEventRecord:
    """Append-only record in audit_events."""

    ticket_id: int | None
    actor: str
    event_type: str
    payload: dict[str, Any]
    created_at: datetime = field(default_factory=_utc_now)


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

    def seed_ticket(self, ticket: TicketRecord) -> None:
        """Insert or replace a ticket record during single-loop test setup."""
        self._tickets[ticket.id] = ticket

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
                    stage=stage,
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
                    state=state,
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
                    self._locks[key] = DeltaLockRecord(
                        repo_id=record.repo_id,
                        ticket_id=record.ticket_id,
                        scope_kind=record.scope_kind,
                        scope_key=record.scope_key,
                        operation=record.operation,
                        lock_state="released",
                        updated_at=now,
                    )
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
            self._tickets[ticket_id] = TicketRecord(
                id=ticket.id,
                repo_id=ticket.repo_id,
                title=ticket.title,
                body=ticket.body,
                mode=ticket.mode,
                state=ticket.state,
                priority=ticket.priority,
                external_forge=ticket.external_forge,
                external_issue_id=ticket.external_issue_id,
                branch_name=ticket.branch_name,
                pr_number=ticket.pr_number,
                exp_id=ticket.exp_id,
                dlt_id=ticket.dlt_id,
                base_commit_sha=ticket.base_commit_sha,
                draft_head_sha=ticket.draft_head_sha,
                approved_contract_hash=approved_contract_hash.strip().lower(),
                approved_by=approved_by,
                approved_at=stamp,
                merged_at=ticket.merged_at,
                created_at=ticket.created_at,
                updated_at=stamp,
            )

    async def update_ticket_state(self, ticket_id: int, state: TicketState) -> None:
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise KeyError(f"Ticket {ticket_id} not found.")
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
                branch_name=ticket.branch_name,
                pr_number=ticket.pr_number,
                exp_id=ticket.exp_id,
                dlt_id=ticket.dlt_id,
                base_commit_sha=ticket.base_commit_sha,
                draft_head_sha=ticket.draft_head_sha,
                approved_contract_hash=ticket.approved_contract_hash,
                approved_by=ticket.approved_by,
                approved_at=ticket.approved_at,
                merged_at=ticket.merged_at,
                created_at=ticket.created_at,
                updated_at=_utc_now(),
            )

    async def append_audit_event(
        self,
        *,
        ticket_id: int | None,
        actor: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        async with self._guard:
            self._audit_events.append(
                AuditEventRecord(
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
        return [
            DeltaLockRecord(
                repo_id=int(row.repo_id),
                ticket_id=int(row.ticket_id),
                scope_kind=cast(LockScopeKind, row.scope_kind),
                scope_key=str(row.scope_key),
                operation=cast(LockOperation, row.operation),
                lock_state=cast(LockState, row.lock_state),
                updated_at=row.updated_at or _utc_now(),
            )
            for row in rows
        ]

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
