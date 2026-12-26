"""In-memory FactoryStateStore mirroring PostgreSQL semantics and event notifications for tests."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, cast

import orjson

from factory_core.db.types import (
    ALL_TICKET_STATES,
    DEFAULT_BREAKER_KEY,
    RETRYABLE_TICKET_STATES,
    WRITE_LOCK_OPERATIONS,
    AgentMcpBinding,
    AgentProfileRecord,
    AgentRole,
    AllocationRuleRecord,
    AllocationStage,
    AuditEventRecord,
    BreakerState,
    CircuitBreakerRecord,
    DeltaLockRecord,
    DeploymentMode,
    FactorySettingsRecord,
    ForgeKind,
    HarnessConfigRecord,
    HarnessName,
    LockAcquireResult,
    LockRequest,
    LockScopeKind,
    LockState,
    McpRiskLevel,
    McpServerRecord,
    McpTransport,
    ProviderConfigRecord,
    RepoRecord,
    RevisionEntityKind,
    RevisionRecord,
    RuntimeLeaseRecord,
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
    _validate_deployment_mode,
    _validate_repo_index_bounds,
    _validate_spec_seq_args,
    agent_snapshot_dict,
    encode_factory_event,
    locks_conflict,
    mcp_snapshot_dict,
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
        self._settings: FactorySettingsRecord | None = None
        self._providers: dict[str, ProviderConfigRecord] = {}
        self._harnesses: dict[HarnessName, HarnessConfigRecord] = {}
        self._mcp_servers: dict[int, McpServerRecord] = {}
        self._next_mcp_id = 1
        self._agent_profiles: dict[int, AgentProfileRecord] = {}
        self._next_agent_id = 1
        self._revisions: list[RevisionRecord] = []
        self._next_revision_id = 1
        self._allocation_rules: dict[int, AllocationRuleRecord] = {}
        self._next_rule_id = 1
        self._runtime_leases: dict[str, RuntimeLeaseRecord] = {}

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
        enabled: bool = True,
        clone_url: str | None = None,
        token_env: str | None = None,
        webhook_secret_env: str | None = None,
        api_base_url: str | None = None,
        index_enabled: bool = True,
        index_history_depth: int | None = None,
        index_max_snapshots: int | None = None,
    ) -> RepoRecord:
        _validate_repo_index_bounds(
            index_history_depth=index_history_depth,
            index_max_snapshots=index_max_snapshots,
        )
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
                        indexed_main_sha=existing.indexed_main_sha,
                        enabled=enabled,
                        clone_url=clone_url,
                        token_env=token_env,
                        webhook_secret_env=webhook_secret_env,
                        api_base_url=api_base_url,
                        index_enabled=bool(index_enabled),
                        index_history_depth=index_history_depth,
                        index_max_snapshots=index_max_snapshots,
                        created_at=existing.created_at,
                    )
                    self._repos[existing.id] = updated
                    rec = updated
                    break
            else:
                repo_id = self._next_repo_id
                self._next_repo_id += 1
                rec = RepoRecord(
                    id=repo_id,
                    slug=norm_slug,
                    forge=forge,
                    default_branch=default_branch,
                    internal_remote_url=internal_remote_url,
                    enabled=enabled,
                    clone_url=clone_url,
                    token_env=token_env,
                    webhook_secret_env=webhook_secret_env,
                    api_base_url=api_base_url,
                    index_enabled=bool(index_enabled),
                    index_history_depth=index_history_depth,
                    index_max_snapshots=index_max_snapshots,
                )
                self._repos[repo_id] = rec
        self._emit_event("repo_updated", {"repo_id": rec.id, "slug": rec.slug, "enabled": rec.enabled})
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
        agent_profile_id: int | None = None,
        agent_version: int | None = None,
        mcp_snapshot: Mapping[str, Any] | None = None,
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
                    agent_profile_id=agent_profile_id,
                    agent_version=agent_version,
                    mcp_snapshot=dict(mcp_snapshot) if mcp_snapshot is not None else None,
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

    # --- Settings, repos, providers, harnesses ---

    async def ensure_default_settings(self, **defaults: Any) -> FactorySettingsRecord:
        async with self._guard:
            if self._settings is None:
                mode = _validate_deployment_mode(str(defaults.get("deployment_mode", "full")))
                raw_ric = defaults.get("remote_index_config")
                self._settings = FactorySettingsRecord(
                    id=1,
                    factory_name=str(defaults.get("factory_name", "eidos-factory")),
                    setup_completed=bool(defaults.get("setup_completed", False)),
                    deployment_mode=mode,
                    remote_index_config=dict(raw_ric) if isinstance(raw_ric, Mapping) else {},
                    base_ref=str(defaults.get("base_ref", "origin/main")),
                    strict_drift=bool(defaults.get("strict_drift", True)),
                    fail_on_warnings=bool(defaults.get("fail_on_warnings", True)),
                    spec_approval=dict(defaults.get("spec_approval") or {}),
                    protected_paths=tuple(defaults.get("protected_paths") or ()),
                    merge_policy=dict(defaults.get("merge_policy") or {}),
                    temporal_address=str(defaults.get("temporal_address", "localhost:7233")),
                    temporal_namespace=str(defaults.get("temporal_namespace", "default")),
                    temporal_task_queue=str(defaults.get("temporal_task_queue", "eidos-factory")),
                    holdout=dict(defaults["holdout"]) if isinstance(defaults.get("holdout"), Mapping) else None,
                    allowed_egress_hosts=tuple(defaults.get("allowed_egress_hosts") or ()),
                    updated_by="system:seed",
                    updated_at=_utc_now(),
                )
            return self._settings

    async def get_factory_settings(self) -> FactorySettingsRecord | None:
        async with self._guard:
            return self._settings

    async def update_factory_settings(
        self,
        *,
        actor: str,
        factory_name: str | None = None,
        setup_completed: bool | None = None,
        deployment_mode: DeploymentMode | None = None,
        remote_index_config: Mapping[str, Any] | None = None,
        base_ref: str | None = None,
        strict_drift: bool | None = None,
        fail_on_warnings: bool | None = None,
        spec_approval: Mapping[str, Any] | None = None,
        protected_paths: Sequence[str] | None = None,
        merge_policy: Mapping[str, Any] | None = None,
        temporal_address: str | None = None,
        temporal_namespace: str | None = None,
        temporal_task_queue: str | None = None,
        holdout: Mapping[str, Any] | None = None,
        clear_holdout: bool = False,
        allowed_egress_hosts: Sequence[str] | None = None,
    ) -> FactorySettingsRecord:
        validated_mode = _validate_deployment_mode(deployment_mode) if deployment_mode is not None else None
        async with self._guard:
            base = self._settings or FactorySettingsRecord()
            new_holdout = None if clear_holdout else (dict(holdout) if holdout is not None else base.holdout)
            updated = replace(
                base,
                factory_name=factory_name if factory_name is not None else base.factory_name,
                setup_completed=setup_completed if setup_completed is not None else base.setup_completed,
                deployment_mode=validated_mode if validated_mode is not None else base.deployment_mode,
                remote_index_config=(
                    dict(remote_index_config) if remote_index_config is not None else base.remote_index_config
                ),
                base_ref=base_ref if base_ref is not None else base.base_ref,
                strict_drift=strict_drift if strict_drift is not None else base.strict_drift,
                fail_on_warnings=fail_on_warnings if fail_on_warnings is not None else base.fail_on_warnings,
                spec_approval=dict(spec_approval) if spec_approval is not None else base.spec_approval,
                protected_paths=tuple(protected_paths) if protected_paths is not None else base.protected_paths,
                merge_policy=dict(merge_policy) if merge_policy is not None else base.merge_policy,
                temporal_address=temporal_address if temporal_address is not None else base.temporal_address,
                temporal_namespace=temporal_namespace if temporal_namespace is not None else base.temporal_namespace,
                temporal_task_queue=temporal_task_queue
                if temporal_task_queue is not None
                else base.temporal_task_queue,
                holdout=new_holdout,
                allowed_egress_hosts=(
                    tuple(allowed_egress_hosts) if allowed_egress_hosts is not None else base.allowed_egress_hosts
                ),
                updated_by=actor[:120],
                updated_at=_utc_now(),
            )
            self._settings = updated
        self._emit_event(
            "settings_updated",
            {
                "setup_completed": updated.setup_completed,
                "deployment_mode": updated.deployment_mode,
                "actor": updated.updated_by,
            },
        )
        return updated

    async def update_repo(
        self,
        repo_id: int,
        *,
        forge: ForgeKind | None = None,
        default_branch: str | None = None,
        enabled: bool | None = None,
        clone_url: str | None = None,
        clear_clone_url: bool = False,
        token_env: str | None = None,
        clear_token_env: bool = False,
        webhook_secret_env: str | None = None,
        clear_webhook_secret_env: bool = False,
        api_base_url: str | None = None,
        clear_api_base_url: bool = False,
        index_enabled: bool | None = None,
        index_history_depth: int | None = None,
        clear_index_history_depth: bool = False,
        index_max_snapshots: int | None = None,
        clear_index_max_snapshots: bool = False,
        actor: str = "system",
    ) -> RepoRecord:
        _validate_repo_index_bounds(
            index_history_depth=None if clear_index_history_depth else index_history_depth,
            index_max_snapshots=None if clear_index_max_snapshots else index_max_snapshots,
        )
        async with self._guard:
            existing = self._repos.get(repo_id)
            if existing is None:
                raise KeyError(f"Repository {repo_id} not found.")
            updated = replace(
                existing,
                forge=forge if forge is not None else existing.forge,
                default_branch=default_branch if default_branch is not None else existing.default_branch,
                enabled=enabled if enabled is not None else existing.enabled,
                clone_url=None if clear_clone_url else (clone_url if clone_url is not None else existing.clone_url),
                token_env=None if clear_token_env else (token_env if token_env is not None else existing.token_env),
                webhook_secret_env=(
                    None
                    if clear_webhook_secret_env
                    else (webhook_secret_env if webhook_secret_env is not None else existing.webhook_secret_env)
                ),
                api_base_url=(
                    None
                    if clear_api_base_url
                    else (api_base_url if api_base_url is not None else existing.api_base_url)
                ),
                index_enabled=bool(index_enabled) if index_enabled is not None else existing.index_enabled,
                index_history_depth=(
                    None
                    if clear_index_history_depth
                    else (index_history_depth if index_history_depth is not None else existing.index_history_depth)
                ),
                index_max_snapshots=(
                    None
                    if clear_index_max_snapshots
                    else (index_max_snapshots if index_max_snapshots is not None else existing.index_max_snapshots)
                ),
            )
            self._repos[repo_id] = updated
        self._emit_event(
            "repo_updated",
            {"repo_id": updated.id, "slug": updated.slug, "enabled": updated.enabled, "actor": actor[:120]},
        )
        return updated

    async def delete_repo(self, repo_id: int, *, actor: str = "system") -> bool:
        async with self._guard:
            if repo_id not in self._repos:
                return False
            if any(t.repo_id == repo_id for t in self._tickets.values()):
                raise ValueError(f"Repository {repo_id} has existing tickets and cannot be deleted.")
            if any(w.repo_id == repo_id for w in self._wave_batches):
                raise ValueError(f"Repository {repo_id} has existing wave batches and cannot be deleted.")
            for rid, rule in list(self._allocation_rules.items()):
                if rule.repo_id == repo_id:
                    del self._allocation_rules[rid]
            for skey in [k for k in self._spec_allocations if k[0] == repo_id]:
                del self._spec_allocations[skey]
            del self._repos[repo_id]
        self._emit_event("repo_updated", {"repo_id": repo_id, "deleted": True, "actor": actor[:120]})
        return True

    async def list_providers(self, *, include_disabled: bool = True) -> list[ProviderConfigRecord]:
        async with self._guard:
            items = [p for p in self._providers.values() if include_disabled or p.enabled]
            return sorted(items, key=lambda p: p.name)

    async def get_provider(self, name: str) -> ProviderConfigRecord | None:
        async with self._guard:
            return self._providers.get(name)

    async def upsert_provider(
        self,
        name: str,
        *,
        api_key_env: str,
        max_concurrent_runs: int = 20,
        backoff_max_retries: int = 5,
        enabled: bool = True,
        actor: str = "system",
    ) -> ProviderConfigRecord:
        rec = ProviderConfigRecord(
            name=name,
            api_key_env=api_key_env,
            max_concurrent_runs=max_concurrent_runs,
            backoff_max_retries=backoff_max_retries,
            enabled=enabled,
            updated_by=actor[:120],
            updated_at=_utc_now(),
        )
        async with self._guard:
            self._providers[name] = rec
        self._emit_event(
            "provider_updated",
            {"provider": name, "enabled": enabled, "max_concurrent_runs": max_concurrent_runs, "actor": actor[:120]},
        )
        return rec

    async def delete_provider(self, name: str, *, actor: str = "system") -> bool:
        async with self._guard:
            if name not in self._providers:
                return False
            if any(a.provider_name == name for a in self._agent_profiles.values()):
                raise ValueError(f"Provider '{name}' is referenced by one or more agent profiles.")
            del self._providers[name]
        self._emit_event("provider_updated", {"provider": name, "deleted": True, "actor": actor[:120]})
        return True

    async def ensure_default_harness(
        self,
        *,
        name: HarnessName,
        image: str,
        default_timeout_seconds: int = 1800,
        max_turns_per_stage: int = 40,
        enabled: bool = True,
    ) -> HarnessConfigRecord:
        async with self._guard:
            existing = self._harnesses.get(name)
            if existing is None:
                existing = HarnessConfigRecord(
                    name=name,
                    image=image,
                    default_timeout_seconds=default_timeout_seconds,
                    max_turns_per_stage=max_turns_per_stage,
                    enabled=enabled,
                    updated_by="system:seed",
                    updated_at=_utc_now(),
                )
                self._harnesses[name] = existing
            return existing

    async def list_harnesses(self, *, include_disabled: bool = True) -> list[HarnessConfigRecord]:
        async with self._guard:
            items = [h for h in self._harnesses.values() if include_disabled or h.enabled]
            return sorted(items, key=lambda h: h.name)

    async def get_harness(self, name: HarnessName) -> HarnessConfigRecord | None:
        async with self._guard:
            return self._harnesses.get(name)

    async def update_harness(
        self,
        name: HarnessName,
        *,
        image: str | None = None,
        default_timeout_seconds: int | None = None,
        max_turns_per_stage: int | None = None,
        enabled: bool | None = None,
        actor: str = "system",
    ) -> HarnessConfigRecord:
        async with self._guard:
            existing = self._harnesses.get(name)
            if existing is None:
                raise KeyError(f"Harness '{name}' not found.")
            updated = replace(
                existing,
                image=image if image is not None else existing.image,
                default_timeout_seconds=(
                    default_timeout_seconds if default_timeout_seconds is not None else existing.default_timeout_seconds
                ),
                max_turns_per_stage=(
                    max_turns_per_stage if max_turns_per_stage is not None else existing.max_turns_per_stage
                ),
                enabled=enabled if enabled is not None else existing.enabled,
                updated_by=actor[:120],
                updated_at=_utc_now(),
            )
            self._harnesses[name] = updated
        self._emit_event("harness_updated", {"harness": name, "enabled": updated.enabled, "actor": actor[:120]})
        return updated

    # --- HTTP-only MCP servers & revisions ---

    def _append_revision_locked(
        self,
        *,
        entity_kind: RevisionEntityKind,
        entity_id: int,
        version: int,
        snapshot: dict[str, Any],
        change_summary: str,
        changed_by: str,
    ) -> None:
        rev = RevisionRecord(
            id=self._next_revision_id,
            entity_kind=entity_kind,
            entity_id=entity_id,
            version=version,
            snapshot=snapshot,
            change_summary=change_summary[:300],
            changed_by=changed_by[:120],
            created_at=_utc_now(),
        )
        self._next_revision_id += 1
        self._revisions.append(rev)

    def _append_audit_locked(
        self,
        *,
        ticket_id: int | None,
        actor: str,
        event_type: str,
        payload: Mapping[str, Any],
    ) -> None:
        ev = AuditEventRecord(
            id=len(self._audit_events) + 1,
            ticket_id=ticket_id,
            actor=actor[:120],
            event_type=event_type,
            payload=dict(payload),
            created_at=_utc_now(),
        )
        self._audit_events.append(ev)

    async def list_mcp_servers(self, *, include_disabled: bool = True) -> list[McpServerRecord]:
        async with self._guard:
            items = [m for m in self._mcp_servers.values() if include_disabled or m.enabled]
            return sorted(items, key=lambda m: m.id)

    async def get_mcp_server(self, mcp_id: int) -> McpServerRecord | None:
        async with self._guard:
            return self._mcp_servers.get(mcp_id)

    async def create_mcp_server(
        self,
        *,
        slug: str,
        display_name: str,
        transport: McpTransport,
        url: str,
        allow_private_host: bool = False,
        auth_header_name: str | None = None,
        auth_token_env: str | None = None,
        risk_level: McpRiskLevel = "read_only",
        declared_tools: Sequence[str] = (),
        enabled: bool = True,
        actor: str = "system",
        change_summary: str = "Created MCP server",
    ) -> McpServerRecord:
        norm_slug = slug.strip().lower()
        now = _utc_now()
        async with self._guard:
            if any(m.slug == norm_slug for m in self._mcp_servers.values()):
                raise ValueError(f"MCP server slug '{norm_slug}' already exists.")
            mcp_id = self._next_mcp_id
            self._next_mcp_id += 1
            rec = McpServerRecord(
                id=mcp_id,
                slug=norm_slug,
                display_name=display_name,
                transport=transport,
                url=url,
                allow_private_host=allow_private_host,
                auth_header_name=auth_header_name,
                auth_token_env=auth_token_env,
                risk_level=risk_level,
                declared_tools=tuple(declared_tools),
                version=1,
                enabled=enabled,
                created_at=now,
                updated_at=now,
            )
            self._mcp_servers[mcp_id] = rec
            self._append_revision_locked(
                entity_kind="mcp_server",
                entity_id=mcp_id,
                version=1,
                snapshot=mcp_snapshot_dict(rec),
                change_summary=change_summary,
                changed_by=actor,
            )
            self._append_audit_locked(
                ticket_id=None,
                actor=actor,
                event_type="mcp_server_created",
                payload={"mcp_id": mcp_id, "slug": norm_slug, "version": 1},
            )
        self._emit_event("mcp_updated", {"mcp_id": rec.id, "slug": rec.slug, "version": rec.version})
        return rec

    async def update_mcp_server(
        self,
        mcp_id: int,
        *,
        display_name: str | None = None,
        transport: McpTransport | None = None,
        url: str | None = None,
        allow_private_host: bool | None = None,
        auth_header_name: str | None = None,
        clear_auth_header: bool = False,
        auth_token_env: str | None = None,
        clear_auth_token_env: bool = False,
        risk_level: McpRiskLevel | None = None,
        declared_tools: Sequence[str] | None = None,
        enabled: bool | None = None,
        actor: str = "system",
        change_summary: str = "Updated MCP server",
    ) -> McpServerRecord:
        async with self._guard:
            existing = self._mcp_servers.get(mcp_id)
            if existing is None:
                raise KeyError(f"MCP server {mcp_id} not found.")
            new_version = existing.version + 1
            rec = replace(
                existing,
                display_name=display_name if display_name is not None else existing.display_name,
                transport=transport if transport is not None else existing.transport,
                url=url if url is not None else existing.url,
                allow_private_host=allow_private_host
                if allow_private_host is not None
                else existing.allow_private_host,
                auth_header_name=(
                    None
                    if clear_auth_header
                    else (auth_header_name if auth_header_name is not None else existing.auth_header_name)
                ),
                auth_token_env=(
                    None
                    if clear_auth_token_env
                    else (auth_token_env if auth_token_env is not None else existing.auth_token_env)
                ),
                risk_level=risk_level if risk_level is not None else existing.risk_level,
                declared_tools=tuple(declared_tools) if declared_tools is not None else existing.declared_tools,
                version=new_version,
                enabled=enabled if enabled is not None else existing.enabled,
                updated_at=_utc_now(),
            )
            self._mcp_servers[mcp_id] = rec
            self._append_revision_locked(
                entity_kind="mcp_server",
                entity_id=mcp_id,
                version=new_version,
                snapshot=mcp_snapshot_dict(rec),
                change_summary=change_summary,
                changed_by=actor,
            )
            self._append_audit_locked(
                ticket_id=None,
                actor=actor,
                event_type="mcp_server_updated",
                payload={"mcp_id": mcp_id, "slug": rec.slug, "version": new_version, "summary": change_summary[:200]},
            )
        self._emit_event("mcp_updated", {"mcp_id": rec.id, "slug": rec.slug, "version": rec.version})
        return rec

    async def delete_mcp_server(self, mcp_id: int, *, actor: str = "system") -> bool:
        async with self._guard:
            if mcp_id not in self._mcp_servers:
                return False
            if any(b.mcp_server_id == mcp_id for a in self._agent_profiles.values() for b in a.mcps):
                raise ValueError(f"MCP server {mcp_id} is attached to one or more agent profiles.")
            slug = self._mcp_servers[mcp_id].slug
            del self._mcp_servers[mcp_id]
            self._append_audit_locked(
                ticket_id=None,
                actor=actor,
                event_type="mcp_server_deleted",
                payload={"mcp_id": mcp_id, "slug": slug},
            )
        self._emit_event("mcp_updated", {"mcp_id": mcp_id, "deleted": True})
        return True

    async def list_revisions(self, entity_kind: RevisionEntityKind, entity_id: int) -> list[RevisionRecord]:
        async with self._guard:
            items = [r for r in self._revisions if r.entity_kind == entity_kind and r.entity_id == entity_id]
            items.sort(key=lambda r: r.version, reverse=True)
            return items

    async def rollback_mcp_server(
        self,
        mcp_id: int,
        *,
        target_version: int,
        actor: str = "system",
    ) -> McpServerRecord:
        async with self._guard:
            existing = self._mcp_servers.get(mcp_id)
            if existing is None:
                raise KeyError(f"MCP server {mcp_id} not found.")
            rev = next(
                (
                    r
                    for r in self._revisions
                    if r.entity_kind == "mcp_server" and r.entity_id == mcp_id and r.version == target_version
                ),
                None,
            )
            if rev is None:
                raise KeyError(f"MCP server {mcp_id} revision {target_version} not found.")
            snap = rev.snapshot
            new_version = existing.version + 1
            rec = replace(
                existing,
                display_name=str(snap["display_name"]),
                transport=cast(McpTransport, snap["transport"]),
                url=str(snap["url"]),
                allow_private_host=bool(snap.get("allow_private_host", False)),
                auth_header_name=snap.get("auth_header_name"),
                auth_token_env=snap.get("auth_token_env"),
                risk_level=cast(McpRiskLevel, snap.get("risk_level", "read_only")),
                declared_tools=tuple(snap.get("declared_tools") or ()),
                enabled=bool(snap.get("enabled", True)),
                version=new_version,
                updated_at=_utc_now(),
            )
            self._mcp_servers[mcp_id] = rec
            summary = f"Rolled back to version {target_version}"
            self._append_revision_locked(
                entity_kind="mcp_server",
                entity_id=mcp_id,
                version=new_version,
                snapshot=mcp_snapshot_dict(rec),
                change_summary=summary,
                changed_by=actor,
            )
            self._append_audit_locked(
                ticket_id=None,
                actor=actor,
                event_type="mcp_server_rolled_back",
                payload={"mcp_id": mcp_id, "target_version": target_version, "version": new_version},
            )
        self._emit_event("mcp_updated", {"mcp_id": rec.id, "slug": rec.slug, "version": rec.version})
        return rec

    # --- Agent profiles, bindings & revisions ---

    async def list_agent_profiles(self, *, include_disabled: bool = True) -> list[AgentProfileRecord]:
        async with self._guard:
            items = [a for a in self._agent_profiles.values() if include_disabled or a.enabled]
            return sorted(items, key=lambda a: a.id)

    async def get_agent_profile(self, agent_id: int) -> AgentProfileRecord | None:
        async with self._guard:
            return self._agent_profiles.get(agent_id)

    async def create_agent_profile(
        self,
        *,
        slug: str,
        display_name: str,
        role: AgentRole,
        harness_name: HarnessName,
        provider_name: str | None,
        model: str | None,
        max_concurrent_runs: int,
        prompt_body: str,
        allowed_builtins: Sequence[str] = (),
        allowed_tool_kinds: Sequence[str] = (),
        mcps: Sequence[AgentMcpBinding] = (),
        enabled: bool = True,
        actor: str = "system",
        change_summary: str = "Created agent profile",
    ) -> AgentProfileRecord:
        norm_slug = slug.strip().lower()
        now = _utc_now()
        async with self._guard:
            if any(a.slug == norm_slug for a in self._agent_profiles.values()):
                raise ValueError(f"Agent profile slug '{norm_slug}' already exists.")
            if harness_name not in self._harnesses:
                raise KeyError(f"Harness '{harness_name}' not found.")
            if provider_name is not None and provider_name not in self._providers:
                raise KeyError(f"Provider '{provider_name}' not found.")
            for binding in mcps:
                if binding.mcp_server_id not in self._mcp_servers:
                    raise KeyError(f"MCP server {binding.mcp_server_id} not found.")
            agent_id = self._next_agent_id
            self._next_agent_id += 1
            dedup_mcps = tuple(sorted({b.mcp_server_id: b for b in mcps}.values(), key=lambda b: b.mcp_server_id))
            rec = AgentProfileRecord(
                id=agent_id,
                slug=norm_slug,
                display_name=display_name,
                role=role,
                harness_name=harness_name,
                provider_name=provider_name,
                model=model,
                max_concurrent_runs=max_concurrent_runs,
                prompt_body=prompt_body,
                allowed_builtins=tuple(allowed_builtins),
                allowed_tool_kinds=tuple(allowed_tool_kinds),
                mcps=dedup_mcps,
                version=1,
                enabled=enabled,
                created_at=now,
                updated_at=now,
            )
            self._agent_profiles[agent_id] = rec
            self._append_revision_locked(
                entity_kind="agent_profile",
                entity_id=agent_id,
                version=1,
                snapshot=agent_snapshot_dict(rec),
                change_summary=change_summary,
                changed_by=actor,
            )
            self._append_audit_locked(
                ticket_id=None,
                actor=actor,
                event_type="agent_profile_created",
                payload={"agent_id": agent_id, "slug": norm_slug, "role": role, "version": 1},
            )
        self._emit_event("agent_updated", {"agent_id": rec.id, "slug": rec.slug, "version": rec.version})
        return rec

    async def update_agent_profile(
        self,
        agent_id: int,
        *,
        display_name: str | None = None,
        role: AgentRole | None = None,
        harness_name: HarnessName | None = None,
        provider_name: str | None = None,
        clear_provider: bool = False,
        model: str | None = None,
        clear_model: bool = False,
        max_concurrent_runs: int | None = None,
        prompt_body: str | None = None,
        allowed_builtins: Sequence[str] | None = None,
        allowed_tool_kinds: Sequence[str] | None = None,
        mcps: Sequence[AgentMcpBinding] | None = None,
        enabled: bool | None = None,
        actor: str = "system",
        change_summary: str = "Updated agent profile",
    ) -> AgentProfileRecord:
        async with self._guard:
            existing = self._agent_profiles.get(agent_id)
            if existing is None:
                raise KeyError(f"Agent profile {agent_id} not found.")
            next_harness = harness_name if harness_name is not None else existing.harness_name
            if next_harness not in self._harnesses:
                raise KeyError(f"Harness '{next_harness}' not found.")
            next_provider = (
                None if clear_provider else (provider_name if provider_name is not None else existing.provider_name)
            )
            if next_provider is not None and next_provider not in self._providers:
                raise KeyError(f"Provider '{next_provider}' not found.")
            if mcps is not None:
                for binding in mcps:
                    if binding.mcp_server_id not in self._mcp_servers:
                        raise KeyError(f"MCP server {binding.mcp_server_id} not found.")
                next_mcps = tuple(sorted({b.mcp_server_id: b for b in mcps}.values(), key=lambda b: b.mcp_server_id))
            else:
                next_mcps = existing.mcps
            new_version = existing.version + 1
            rec = replace(
                existing,
                display_name=display_name if display_name is not None else existing.display_name,
                role=role if role is not None else existing.role,
                harness_name=next_harness,
                provider_name=next_provider,
                model=None if clear_model else (model if model is not None else existing.model),
                max_concurrent_runs=(
                    max_concurrent_runs if max_concurrent_runs is not None else existing.max_concurrent_runs
                ),
                prompt_body=prompt_body if prompt_body is not None else existing.prompt_body,
                allowed_builtins=(
                    tuple(allowed_builtins) if allowed_builtins is not None else existing.allowed_builtins
                ),
                allowed_tool_kinds=(
                    tuple(allowed_tool_kinds) if allowed_tool_kinds is not None else existing.allowed_tool_kinds
                ),
                mcps=next_mcps,
                version=new_version,
                enabled=enabled if enabled is not None else existing.enabled,
                updated_at=_utc_now(),
            )
            self._agent_profiles[agent_id] = rec
            self._append_revision_locked(
                entity_kind="agent_profile",
                entity_id=agent_id,
                version=new_version,
                snapshot=agent_snapshot_dict(rec),
                change_summary=change_summary,
                changed_by=actor,
            )
            self._append_audit_locked(
                ticket_id=None,
                actor=actor,
                event_type="agent_profile_updated",
                payload={
                    "agent_id": agent_id,
                    "slug": rec.slug,
                    "version": new_version,
                    "summary": change_summary[:200],
                },
            )
        self._emit_event("agent_updated", {"agent_id": rec.id, "slug": rec.slug, "version": rec.version})
        return rec

    async def delete_agent_profile(self, agent_id: int, *, actor: str = "system") -> bool:
        async with self._guard:
            if agent_id not in self._agent_profiles:
                return False
            if any(r.agent_profile_id == agent_id for r in self._allocation_rules.values()):
                raise ValueError(f"Agent profile {agent_id} is referenced by one or more allocation rules.")
            slug = self._agent_profiles[agent_id].slug
            del self._agent_profiles[agent_id]
            self._append_audit_locked(
                ticket_id=None,
                actor=actor,
                event_type="agent_profile_deleted",
                payload={"agent_id": agent_id, "slug": slug},
            )
        self._emit_event("agent_updated", {"agent_id": agent_id, "deleted": True})
        return True

    async def rollback_agent_profile(
        self,
        agent_id: int,
        *,
        target_version: int,
        actor: str = "system",
    ) -> AgentProfileRecord:
        async with self._guard:
            existing = self._agent_profiles.get(agent_id)
            if existing is None:
                raise KeyError(f"Agent profile {agent_id} not found.")
            rev = next(
                (
                    r
                    for r in self._revisions
                    if r.entity_kind == "agent_profile" and r.entity_id == agent_id and r.version == target_version
                ),
                None,
            )
            if rev is None:
                raise KeyError(f"Agent profile {agent_id} revision {target_version} not found.")
            snap = rev.snapshot
            bindings: list[AgentMcpBinding] = []
            for raw_b in snap.get("mcps") or ():
                mid = int(raw_b["mcp_server_id"])
                if mid not in self._mcp_servers:
                    raise ValueError(f"Cannot rollback: MCP server {mid} no longer exists.")
                bindings.append(
                    AgentMcpBinding(mcp_server_id=mid, allowed_tools=tuple(raw_b.get("allowed_tools") or ()))
                )
            prov = snap.get("provider_name")
            if prov is not None and prov not in self._providers:
                raise ValueError(f"Cannot rollback: provider '{prov}' no longer exists.")
            new_version = existing.version + 1
            rec = replace(
                existing,
                display_name=str(snap["display_name"]),
                role=cast(AgentRole, snap["role"]),
                harness_name=cast(HarnessName, snap["harness_name"]),
                provider_name=prov,
                model=snap.get("model"),
                max_concurrent_runs=int(snap["max_concurrent_runs"]),
                prompt_body=str(snap["prompt_body"]),
                allowed_builtins=tuple(snap.get("allowed_builtins") or ()),
                allowed_tool_kinds=tuple(snap.get("allowed_tool_kinds") or ()),
                mcps=tuple(sorted(bindings, key=lambda b: b.mcp_server_id)),
                enabled=bool(snap.get("enabled", True)),
                version=new_version,
                updated_at=_utc_now(),
            )
            self._agent_profiles[agent_id] = rec
            summary = f"Rolled back to version {target_version}"
            self._append_revision_locked(
                entity_kind="agent_profile",
                entity_id=agent_id,
                version=new_version,
                snapshot=agent_snapshot_dict(rec),
                change_summary=summary,
                changed_by=actor,
            )
            self._append_audit_locked(
                ticket_id=None,
                actor=actor,
                event_type="agent_profile_rolled_back",
                payload={"agent_id": agent_id, "target_version": target_version, "version": new_version},
            )
        self._emit_event("agent_updated", {"agent_id": rec.id, "slug": rec.slug, "version": rec.version})
        return rec

    # --- Allocation rules & utilization ---

    async def list_allocation_rules(
        self,
        *,
        stage: AllocationStage | None = None,
        repo_id: int | None = None,
        include_disabled: bool = True,
    ) -> list[AllocationRuleRecord]:
        async with self._guard:
            items = [
                r
                for r in self._allocation_rules.values()
                if (include_disabled or r.enabled)
                and (stage is None or r.stage == stage)
                and (repo_id is None or r.repo_id == repo_id)
            ]
            items.sort(key=lambda r: (r.priority, r.id))
            return items

    async def get_allocation_rule(self, rule_id: int) -> AllocationRuleRecord | None:
        async with self._guard:
            return self._allocation_rules.get(rule_id)

    async def create_allocation_rule(
        self,
        *,
        repo_id: int | None,
        mode: TicketMode | None,
        stage: AllocationStage,
        domain_tag: str | None,
        label_tag: str | None,
        priority: int,
        agent_profile_id: int,
        enabled: bool = True,
        actor: str = "system",
    ) -> AllocationRuleRecord:
        now = _utc_now()
        async with self._guard:
            if repo_id is not None and repo_id not in self._repos:
                raise KeyError(f"Repository {repo_id} not found.")
            if agent_profile_id not in self._agent_profiles:
                raise KeyError(f"Agent profile {agent_profile_id} not found.")
            rid = self._next_rule_id
            self._next_rule_id += 1
            rec = AllocationRuleRecord(
                id=rid,
                repo_id=repo_id,
                mode=mode,
                stage=stage,
                domain_tag=domain_tag,
                label_tag=label_tag,
                priority=priority,
                agent_profile_id=agent_profile_id,
                enabled=enabled,
                created_at=now,
                updated_at=now,
            )
            self._allocation_rules[rid] = rec
        self._emit_event("allocation_updated", {"rule_id": rec.id, "stage": rec.stage, "actor": actor[:120]})
        return rec

    async def update_allocation_rule(
        self,
        rule_id: int,
        *,
        repo_id: int | None = None,
        clear_repo: bool = False,
        mode: TicketMode | None = None,
        clear_mode: bool = False,
        stage: AllocationStage | None = None,
        domain_tag: str | None = None,
        clear_domain_tag: bool = False,
        label_tag: str | None = None,
        clear_label_tag: bool = False,
        priority: int | None = None,
        agent_profile_id: int | None = None,
        enabled: bool | None = None,
        actor: str = "system",
    ) -> AllocationRuleRecord:
        async with self._guard:
            existing = self._allocation_rules.get(rule_id)
            if existing is None:
                raise KeyError(f"Allocation rule {rule_id} not found.")
            next_repo = None if clear_repo else (repo_id if repo_id is not None else existing.repo_id)
            if next_repo is not None and next_repo not in self._repos:
                raise KeyError(f"Repository {next_repo} not found.")
            next_agent = agent_profile_id if agent_profile_id is not None else existing.agent_profile_id
            if next_agent not in self._agent_profiles:
                raise KeyError(f"Agent profile {next_agent} not found.")
            rec = replace(
                existing,
                repo_id=next_repo,
                mode=None if clear_mode else (mode if mode is not None else existing.mode),
                stage=stage if stage is not None else existing.stage,
                domain_tag=None
                if clear_domain_tag
                else (domain_tag if domain_tag is not None else existing.domain_tag),
                label_tag=None if clear_label_tag else (label_tag if label_tag is not None else existing.label_tag),
                priority=priority if priority is not None else existing.priority,
                agent_profile_id=next_agent,
                enabled=enabled if enabled is not None else existing.enabled,
                updated_at=_utc_now(),
            )
            self._allocation_rules[rule_id] = rec
        self._emit_event("allocation_updated", {"rule_id": rec.id, "stage": rec.stage, "actor": actor[:120]})
        return rec

    async def delete_allocation_rule(self, rule_id: int, *, actor: str = "system") -> bool:
        async with self._guard:
            if rule_id not in self._allocation_rules:
                return False
            del self._allocation_rules[rule_id]
        self._emit_event("allocation_updated", {"rule_id": rule_id, "deleted": True, "actor": actor[:120]})
        return True

    async def list_active_runtime_leases(self) -> list[RuntimeLeaseRecord]:
        now = _utc_now()
        async with self._guard:
            return [lease for lease in self._runtime_leases.values() if lease.expires_at > now]

    async def acquire_runtime_lease(
        self,
        lease_id: str,
        *,
        provider_name: str,
        provider_max_concurrent: int,
        worker_id: str,
        agent_profile_id: int | None = None,
        agent_max_concurrent: int | None = None,
        ceiling: int | None = None,
        ticket_id: int | None = None,
        ttl_seconds: int = 120,
    ) -> bool:
        if not lease_id.strip() or not provider_name.strip() or not worker_id.strip():
            raise ValueError("lease_id, provider_name, and worker_id must be non-empty.")
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be >= 1.")
        if provider_max_concurrent < 1:
            return False
        if agent_profile_id is not None and agent_max_concurrent is not None and agent_max_concurrent < 1:
            return False
        eff_provider_cap = min(provider_max_concurrent, ceiling) if ceiling is not None else provider_max_concurrent
        eff_agent_cap = (
            min(agent_max_concurrent, ceiling)
            if (agent_max_concurrent is not None and ceiling is not None)
            else agent_max_concurrent
        )
        now = _utc_now()
        async with self._guard:
            for key in [k for k, v in self._runtime_leases.items() if v.expires_at <= now]:
                del self._runtime_leases[key]
            existing = self._runtime_leases.get(lease_id)
            if existing is not None:
                if existing.worker_id == worker_id:
                    self._runtime_leases[lease_id] = replace(
                        existing,
                        heartbeat_at=now,
                        expires_at=now + timedelta(seconds=ttl_seconds),
                    )
                    return True
                return False
            if ceiling is not None and len(self._runtime_leases) >= ceiling:
                return False
            provider_active = sum(1 for v in self._runtime_leases.values() if v.provider_name == provider_name)
            if provider_active >= eff_provider_cap:
                return False
            if agent_profile_id is not None and eff_agent_cap is not None:
                agent_active = sum(1 for v in self._runtime_leases.values() if v.agent_profile_id == agent_profile_id)
                if agent_active >= eff_agent_cap:
                    return False
            self._runtime_leases[lease_id] = RuntimeLeaseRecord(
                lease_id=lease_id,
                provider_name=provider_name,
                agent_profile_id=agent_profile_id,
                ticket_id=ticket_id,
                worker_id=worker_id,
                acquired_at=now,
                heartbeat_at=now,
                expires_at=now + timedelta(seconds=ttl_seconds),
            )
        self._emit_event(
            "lease_changed",
            {"provider": provider_name, "agent_profile_id": agent_profile_id, "action": "acquired"},
        )
        return True

    async def heartbeat_runtime_lease(
        self,
        lease_id: str,
        *,
        worker_id: str,
        ttl_seconds: int = 120,
    ) -> bool:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be >= 1.")
        now = _utc_now()
        async with self._guard:
            existing = self._runtime_leases.get(lease_id)
            if existing is None or existing.expires_at <= now or existing.worker_id != worker_id:
                if existing is not None and existing.expires_at <= now:
                    del self._runtime_leases[lease_id]
                return False
            self._runtime_leases[lease_id] = replace(
                existing,
                heartbeat_at=now,
                expires_at=now + timedelta(seconds=ttl_seconds),
            )
            return True

    async def release_runtime_lease(self, lease_id: str, *, worker_id: str | None = None) -> bool:
        async with self._guard:
            existing = self._runtime_leases.get(lease_id)
            if existing is None:
                return False
            if worker_id is not None and existing.worker_id != worker_id:
                return False
            del self._runtime_leases[lease_id]
        self._emit_event(
            "lease_changed",
            {"provider": existing.provider_name, "agent_profile_id": existing.agent_profile_id, "action": "released"},
        )
        return True
