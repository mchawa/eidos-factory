"""In-memory FactoryStateStore mirroring PostgreSQL semantics and event notifications for tests."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, cast

import orjson

from eidos_factory.db.types import (
    ALL_TICKET_STATES,
    DEFAULT_BREAKER_KEY,
    RETRYABLE_TICKET_STATES,
    WRITE_LOCK_OPERATIONS,
    AuditEventRecord,
    BreakerState,
    CircuitBreakerRecord,
    DeltaLockRecord,
    ForgeKind,
    LockAcquireResult,
    LockRequest,
    LockScopeKind,
    LockState,
    RepoRecord,
    SpecPrefix,
    TicketMode,
    TicketRecord,
    TicketState,
    WaveBatchRecord,
    WaveBatchState,
    WorkerRunRecord,
    WorkerStage,
    _deduplicate_lock_requests,
    _utc_now,
    _validate_breaker_args,
    _validate_spec_seq_args,
    encode_factory_event,
    locks_conflict,
)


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
        self._circuit_breakers: dict[str, CircuitBreakerRecord] = {}
        self._event_listeners: set[Callable[[dict[str, Any]], None]] = set()

    def add_event_listener(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Register a local listener receiving encoded factory events (mirrors PostgreSQL LISTEN/NOTIFY)."""
        self._event_listeners.add(callback)
        return lambda: self._event_listeners.discard(callback)

    def _emit_event(self, event: str, data: Mapping[str, Any]) -> None:
        if not self._event_listeners:
            return
        parsed = orjson.loads(encode_factory_event(event, data))
        if not isinstance(parsed, dict):
            return
        for callback in list(self._event_listeners):
            with contextlib.suppress(Exception):
                callback(parsed)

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
        created = False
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
            created = True
        if created:
            self._emit_event("ticket_updated", {"ticket_id": ticket_id, "repo_id": repo_id, "state": state})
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
            self._tickets[ticket_id] = replace(
                ticket,
                state=state,
                branch_name=branch_name,
                pr_number=pr_number,
                dlt_id=dlt_id or ticket.dlt_id,
                draft_head_sha=draft_head_sha.strip(),
                approved_contract_hash=(
                    approved_contract_hash.strip().lower()
                    if approved_contract_hash is not None
                    else ticket.approved_contract_hash
                ),
                updated_at=stamp,
            )
            repo_id = ticket.repo_id
        self._emit_event(
            "ticket_updated",
            {"ticket_id": ticket_id, "repo_id": repo_id, "state": state, "pr_number": pr_number},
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
                    self._tickets[tid] = replace(
                        ticket,
                        state=target_state,
                        merged_at=now if merged else ticket.merged_at,
                        updated_at=now,
                    )
                    for key, lock in list(self._locks.items()):
                        if lock.repo_id == repo_id and lock.ticket_id == tid and lock.lock_state != "released":
                            self._locks[key] = replace(lock, lock_state="released", updated_at=now)
                    released_tickets.append(tid)
        if released_tickets:
            self._emit_event(
                "pr_merged" if merged else "pr_closed",
                {"repo_id": repo_id, "pr_number": pr_number, "ticket_ids": sorted(released_tickets)},
            )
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
        now = _utc_now()
        async with self._guard:
            batch_id = len(self._wave_batches) + 1
            self._wave_batches.append(
                WaveBatchRecord(
                    id=batch_id,
                    repo_id=repo_id,
                    wave_branch=wave_branch,
                    state=cast(WaveBatchState, state),
                    ticket_ids=tuple(int(t) for t in ticket_ids),
                    created_at=now,
                    merged_at=now if state == "merged" else None,
                )
            )
        self._emit_event(
            "wave_updated",
            {"batch_id": batch_id, "repo_id": repo_id, "state": state, "wave_branch": wave_branch},
        )
        return batch_id

    async def update_wave_batch(
        self,
        batch_id: int,
        *,
        state: WaveBatchState,
        ticket_ids: Sequence[int] | None = None,
        merged: bool = False,
    ) -> WaveBatchRecord:
        now = _utc_now()
        async with self._guard:
            for idx, existing in enumerate(self._wave_batches):
                if existing.id == batch_id:
                    updated = replace(
                        existing,
                        state=state,
                        ticket_ids=tuple(int(t) for t in ticket_ids) if ticket_ids is not None else existing.ticket_ids,
                        merged_at=now if merged or state == "merged" else existing.merged_at,
                    )
                    self._wave_batches[idx] = updated
                    break
            else:
                raise KeyError(f"Wave batch {batch_id} not found.")
        self._emit_event(
            "wave_updated",
            {"batch_id": updated.id, "repo_id": updated.repo_id, "state": updated.state},
        )
        return updated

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
            res = LockAcquireResult(
                acquired=not conflicting_tickets,
                conflicting_ticket_ids=tuple(sorted(conflicting_tickets)),
                conflicting_scope_keys=tuple(sorted(conflicting_scopes)),
            )
        self._emit_event(
            "locks_changed",
            {"repo_id": repo_id, "ticket_id": ticket_id, "acquired": res.acquired},
        )
        return res

    async def release_locks(self, repo_id: int, ticket_id: int) -> int:
        now = _utc_now()
        updated = 0
        async with self._guard:
            for key, record in list(self._locks.items()):
                if record.repo_id == repo_id and record.ticket_id == ticket_id and record.lock_state != "released":
                    self._locks[key] = replace(record, lock_state="released", updated_at=now)
                    updated += 1
        if updated:
            self._emit_event("locks_released", {"repo_id": repo_id, "ticket_id": ticket_id, "released_count": updated})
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
            repo_id = ticket.repo_id
        self._emit_event("spec_approved", {"ticket_id": ticket_id, "repo_id": repo_id, "actor": approved_by})

    async def update_ticket_state(self, ticket_id: int, state: TicketState) -> None:
        now = _utc_now()
        async with self._guard:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise KeyError(f"Ticket {ticket_id} not found.")
            merged_at = now if state == "merged" and ticket.merged_at is None else ticket.merged_at
            self._tickets[ticket_id] = replace(ticket, state=state, merged_at=merged_at, updated_at=now)
            repo_id = ticket.repo_id
        self._emit_event("ticket_updated", {"ticket_id": ticket_id, "repo_id": repo_id, "state": state})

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
        self._emit_event(
            event_type,
            {"ticket_id": ticket_id, "actor": actor, "event_type": event_type, "audit_id": next_id},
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
        self._emit_event("ticket_created", {"ticket_id": rec.id, "repo_id": repo_id, "state": "queued"})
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
            repo_id = ticket.repo_id
        self._emit_event("spec_approved", {"ticket_id": ticket_id, "repo_id": repo_id, "actor": approved_by})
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
        self._emit_event("ticket_retried", {"ticket_id": updated.id, "repo_id": updated.repo_id, "state": "queued"})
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
        self._emit_event("ticket_flags_updated", {"ticket_id": updated.id, "repo_id": updated.repo_id})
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

    async def get_circuit_breaker(self, breaker_key: str = DEFAULT_BREAKER_KEY) -> CircuitBreakerRecord:
        key = breaker_key.strip() or DEFAULT_BREAKER_KEY
        async with self._guard:
            existing = self._circuit_breakers.get(key)
            if existing is not None:
                return existing
            return CircuitBreakerRecord(breaker_key=key)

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
        key, validated_state, rate = _validate_breaker_args(breaker_key, state, failure_rate)
        now = _utc_now()
        record = CircuitBreakerRecord(
            breaker_key=key,
            state=validated_state,
            manual_override=bool(manual_override),
            failure_rate=rate,
            reason=reason[:300] if reason is not None else None,
            updated_by=updated_by[:120] if updated_by is not None else None,
            updated_at=now,
        )
        async with self._guard:
            self._circuit_breakers[key] = record
        self._emit_event(
            "circuit_breaker_changed",
            {
                "breaker_key": key,
                "state": record.state,
                "manual_override": record.manual_override,
                "failure_rate": round(record.failure_rate, 4),
                "reason": record.reason,
                "updated_by": record.updated_by,
                "updated_at": now.isoformat(),
            },
        )
        return record

    async def is_dispatch_allowed(self, breaker_key: str = DEFAULT_BREAKER_KEY) -> bool:
        rec = await self.get_circuit_breaker(breaker_key)
        return rec.state != "open"
