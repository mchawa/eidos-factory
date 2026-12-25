"""Operational state store, atomic spec ID allocator, and lock repository."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import orjson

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


def _parse_update_count(status: str) -> int:
    parts = status.split()
    return int(parts[-1]) if parts and parts[-1].isdigit() else 0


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
    approved_contract_hash: str | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)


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

    async def allocate_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int) -> int:
        """Atomically increment and return the next sequence integer for (repo_id, prefix, year)."""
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
        self._spec_allocations: dict[tuple[int, SpecPrefix, int], int] = {}
        self._locks: dict[tuple[int, int, LockScopeKind, str], DeltaLockRecord] = {}
        self._tickets: dict[int, TicketRecord] = {}
        self._audit_events: list[AuditEventRecord] = []

    def seed_ticket(self, ticket: TicketRecord) -> None:
        """Insert or replace a ticket record during single-loop test setup."""
        self._tickets[ticket.id] = ticket

    def get_ticket(self, ticket_id: int) -> TicketRecord | None:
        """Return a ticket record if present."""
        return self._tickets.get(ticket_id)

    @property
    def audit_events(self) -> tuple[AuditEventRecord, ...]:
        """Return recorded audit events."""
        return tuple(self._audit_events)

    async def allocate_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int) -> int:
        async with self._guard:
            key = (repo_id, prefix, year)
            next_seq = self._spec_allocations.get(key, 0) + 1
            self._spec_allocations[key] = next_seq
            return next_seq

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
                self._locks[key] = DeltaLockRecord(
                    repo_id=repo_id,
                    ticket_id=ticket_id,
                    scope_kind=req.scope_kind,
                    scope_key=req.scope_key,
                    operation=req.operation,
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
                approved_contract_hash=approved_contract_hash.strip().lower(),
                approved_by=approved_by,
                approved_at=stamp,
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
                approved_contract_hash=ticket.approved_contract_hash,
                approved_by=ticket.approved_by,
                approved_at=ticket.approved_at,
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
            if (
                head_sha is not None
                and chosen.base_commit_sha is not None
                and chosen.base_commit_sha.strip().lower() != head_sha.strip().lower()
            ):
                return None
            return (chosen.id, str(chosen.approved_contract_hash))


class DBConnection(Protocol):
    """Minimal asyncpg-compatible connection interface."""

    def transaction(self) -> AbstractAsyncContextManager[Any]: ...

    async def execute(self, query: str, *args: Any) -> str: ...

    async def fetch(self, query: str, *args: Any) -> Sequence[Mapping[str, Any]]: ...

    async def fetchrow(self, query: str, *args: Any) -> Mapping[str, Any] | None: ...

    async def fetchval(self, query: str, *args: Any) -> Any: ...


class DBPool(Protocol):
    """Minimal asyncpg-compatible connection pool interface."""

    def acquire(self) -> AbstractAsyncContextManager[DBConnection]: ...


class PostgresFactoryStateStore:
    """PostgreSQL implementation backed by an asyncpg-compatible pool."""

    def __init__(self, pool: DBPool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[DBConnection]:
        async with self._pool.acquire() as conn, conn.transaction():
            yield conn

    async def allocate_spec_seq(self, repo_id: int, prefix: SpecPrefix, year: int) -> int:
        sql = """
            INSERT INTO spec_allocations (repo_id, prefix, year, last_seq)
            VALUES ($1, $2, $3, 1)
            ON CONFLICT (repo_id, prefix, year)
            DO UPDATE SET last_seq = spec_allocations.last_seq + 1
            RETURNING last_seq
        """
        async with self._pool.acquire() as conn:
            seq = await conn.fetchval(sql, repo_id, prefix, year)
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
        async with self._transaction() as conn:
            # Domain-separated advisory lock per repository prevents deadlocks on overlapping lock sets.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                f"eidos-factory:delta_locks:{repo_id}",
            )
            rows = await conn.fetch(
                """
                SELECT ticket_id, scope_key, operation
                FROM delta_locks
                WHERE repo_id = $1
                  AND ticket_id <> $2
                  AND lock_state = 'held'
                  AND scope_key = ANY($3::text[])
                """,
                repo_id,
                ticket_id,
                all_keys,
            )
            conflicting_tickets: set[int] = set()
            conflicting_scopes: set[str] = set()
            for row in rows:
                scope_key = str(row["scope_key"])
                existing_op = str(row["operation"])
                if scope_key in write_keys or existing_op in WRITE_LOCK_OPERATIONS:
                    conflicting_tickets.add(int(row["ticket_id"]))
                    conflicting_scopes.add(scope_key)

            target_state: LockState = "declared" if conflicting_tickets else "held"
            upsert_sql = """
                INSERT INTO delta_locks (repo_id, ticket_id, scope_kind, scope_key, operation, lock_state, updated_at)
                SELECT $1, $2, u.scope_kind, u.scope_key, u.operation, $6, now()
                FROM UNNEST($3::text[], $4::text[], $5::text[]) AS u(scope_kind, scope_key, operation)
                ON CONFLICT (repo_id, ticket_id, scope_kind, scope_key)
                DO UPDATE SET
                    operation = EXCLUDED.operation,
                    lock_state = EXCLUDED.lock_state,
                    updated_at = now()
                WHERE NOT (delta_locks.lock_state = 'held' AND EXCLUDED.lock_state = 'declared')
            """
            await conn.execute(
                upsert_sql,
                repo_id,
                ticket_id,
                [req.scope_kind for req in deduped],
                [req.scope_key for req in deduped],
                [req.operation for req in deduped],
                target_state,
            )

            return LockAcquireResult(
                acquired=not conflicting_tickets,
                conflicting_ticket_ids=tuple(sorted(conflicting_tickets)),
                conflicting_scope_keys=tuple(sorted(conflicting_scopes)),
            )

    async def release_locks(self, repo_id: int, ticket_id: int) -> int:
        sql = """
            UPDATE delta_locks
            SET lock_state = 'released', updated_at = now()
            WHERE repo_id = $1
              AND ticket_id = $2
              AND lock_state IN ('declared', 'held')
        """
        async with self._pool.acquire() as conn:
            status = await conn.execute(sql, repo_id, ticket_id)
        return _parse_update_count(status)

    async def list_active_locks(self, repo_id: int) -> list[DeltaLockRecord]:
        sql = """
            SELECT repo_id, ticket_id, scope_kind, scope_key, operation, lock_state, updated_at
            FROM delta_locks
            WHERE repo_id = $1
              AND lock_state IN ('declared', 'held')
            ORDER BY ticket_id, scope_kind, scope_key
        """
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(sql, repo_id)
        return [
            DeltaLockRecord(
                repo_id=int(row["repo_id"]),
                ticket_id=int(row["ticket_id"]),
                scope_kind=row["scope_kind"],
                scope_key=str(row["scope_key"]),
                operation=row["operation"],
                lock_state=row["lock_state"],
                updated_at=row["updated_at"],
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
        sql = """
            UPDATE tickets
            SET approved_contract_hash = $2,
                approved_by = $3,
                approved_at = $4,
                updated_at = now()
            WHERE id = $1
        """
        async with self._pool.acquire() as conn:
            status = await conn.execute(sql, ticket_id, approved_contract_hash.strip().lower(), approved_by, stamp)
        if _parse_update_count(status) == 0:
            raise KeyError(f"Ticket {ticket_id} not found.")

    async def update_ticket_state(self, ticket_id: int, state: TicketState) -> None:
        sql = "UPDATE tickets SET state = $2, updated_at = now() WHERE id = $1"
        async with self._pool.acquire() as conn:
            status = await conn.execute(sql, ticket_id, state)
        if _parse_update_count(status) == 0:
            raise KeyError(f"Ticket {ticket_id} not found.")

    async def append_audit_event(
        self,
        *,
        ticket_id: int | None,
        actor: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        sql = """
            INSERT INTO audit_events (ticket_id, actor, event_type, payload)
            VALUES ($1, $2, $3, $4::jsonb)
        """
        async with self._pool.acquire() as conn:
            await conn.execute(sql, ticket_id, actor, event_type, orjson.dumps(dict(payload or {})).decode("utf-8"))

    async def find_waiting_ticket_by_pr(
        self,
        repo_id: int,
        pr_number: int,
        *,
        head_sha: str | None = None,
    ) -> tuple[int, str] | None:
        sql = """
            SELECT id, approved_contract_hash, base_commit_sha
            FROM tickets
            WHERE repo_id = $1
              AND pr_number = $2
              AND state = 'awaiting_spec_approval'
              AND approved_contract_hash IS NOT NULL
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(sql, repo_id, pr_number)
        if row is None or not row["approved_contract_hash"]:
            return None
        base_sha = row.get("base_commit_sha")
        if head_sha is not None and base_sha is not None and str(base_sha).strip().lower() != head_sha.strip().lower():
            return None
        return (int(row["id"]), str(row["approved_contract_hash"]))
