"""PostgreSQL FactoryStateStore (SQLModel + SQLAlchemy async + Psycopg v3) and LISTEN/NOTIFY helper."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from itertools import batched
from typing import Any, cast

import orjson
import psycopg
from psycopg import sql as pg_sql
from sqlalchemy import and_, case, delete, func, not_, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlmodel import col

from factory_core.db.migrate import normalize_psycopg_url
from factory_core.db.models import (
    AgentProfile,
    AgentProfileMcp,
    AgentProfileRevision,
    AllocationRule,
    AuditEvent,
    CircuitBreakerState,
    DeltaLock,
    FactorySettings,
    HarnessConfigRow,
    McpServer,
    ProviderConfigRow,
    Repo,
    RuntimeLease,
    SpecAllocation,
    StagedArtifact,
    Ticket,
    WaveBatch,
    WorkerRun,
)
from factory_core.db.types import (
    _MAX_BIGINT,
    ALL_TICKET_STATES,
    DEFAULT_BREAKER_KEY,
    FACTORY_EVENTS_CHANNEL,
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
    _agent_model_to_record,
    _allocation_model_to_record,
    _audit_model_to_record,
    _circuit_breaker_model_to_record,
    _deduplicate_lock_requests,
    _escape_ilike,
    _harness_model_to_record,
    _lease_model_to_record,
    _lock_model_to_record,
    _mcp_model_to_record,
    _provider_model_to_record,
    _repo_model_to_record,
    _revision_model_to_record,
    _settings_model_to_record,
    _ticket_model_to_record,
    _utc_now,
    _validate_breaker_args,
    _validate_deployment_mode,
    _validate_repo_index_bounds,
    _validate_spec_seq_args,
    _wave_batch_model_to_record,
    _worker_run_model_to_record,
    agent_snapshot_dict,
    encode_factory_event,
    mcp_snapshot_dict,
    validate_pg_channel,
)

_LOCK_LOOKUP_CHUNK_SIZE = 10_000
_LOCK_UPSERT_CHUNK_SIZE = 5_000


def _to_libpq_dsn(database_url: str) -> str:
    """Validate and convert a SQLAlchemy/PostgreSQL URL to a libpq DSN for psycopg.AsyncConnection."""
    normalized = normalize_psycopg_url(database_url)
    return normalized.replace("postgresql+psycopg://", "postgresql://", 1)


async def listen_factory_events(
    database_url: str,
    *,
    channel: str = FACTORY_EVENTS_CHANNEL,
    stop_event: asyncio.Event | None = None,
    poll_timeout_seconds: float = 1.0,
    reconnect_delay_seconds: float = 1.0,
    max_reconnect_delay_seconds: float = 30.0,
) -> AsyncIterator[dict[str, Any]]:
    """Stream operational events from PostgreSQL LISTEN/NOTIFY with automatic reconnect."""
    safe_channel = validate_pg_channel(channel)
    libpq_dsn = _to_libpq_dsn(database_url)
    delay = max(0.05, reconnect_delay_seconds)
    while stop_event is None or not stop_event.is_set():
        try:
            async with await psycopg.AsyncConnection.connect(libpq_dsn, autocommit=True) as conn:
                delay = max(0.05, reconnect_delay_seconds)
                await conn.execute(pg_sql.SQL("LISTEN {}").format(pg_sql.Identifier(safe_channel)))
                while stop_event is None or not stop_event.is_set():
                    async for notify in conn.notifies(timeout=poll_timeout_seconds):
                        if stop_event is not None and stop_event.is_set():
                            return
                        try:
                            parsed = orjson.loads(notify.payload)
                        except orjson.JSONDecodeError:
                            continue
                        if isinstance(parsed, dict):
                            yield parsed
        except asyncio.CancelledError:
            raise
        except (psycopg.Error, OSError):
            if stop_event is not None and stop_event.is_set():
                return
            if stop_event is not None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                    return
            else:
                await asyncio.sleep(delay)
            delay = min(max_reconnect_delay_seconds, delay * 2.0)


class PostgresFactoryStateStore:
    """PostgreSQL implementation backed by SQLModel models, SQLAlchemy async, and Psycopg v3."""

    def __init__(
        self,
        engine: AsyncEngine | None = None,
        *,
        session_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
        notify_channel: str | None = FACTORY_EVENTS_CHANNEL,
    ) -> None:
        if engine is None and session_factory is None:
            raise ValueError("Provide either engine or session_factory.")
        self._engine = engine
        self._session_factory = session_factory
        self._notify_channel = validate_pg_channel(notify_channel) if notify_channel is not None else None

    def _open_session(self) -> AbstractAsyncContextManager[Any]:
        if self._session_factory is not None:
            return self._session_factory()
        assert self._engine is not None
        return AsyncSession(self._engine, expire_on_commit=False)

    async def _emit_notify(self, session: Any, event: str, data: Mapping[str, Any]) -> None:
        if self._notify_channel is None:
            return
        await session.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": self._notify_channel, "payload": encode_factory_event(event, data)},
        )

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
        stmt = (
            pg_insert(Repo)
            .values(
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
            .on_conflict_do_update(
                index_elements=["slug"],
                set_={
                    "forge": forge,
                    "default_branch": default_branch,
                    "internal_remote_url": internal_remote_url,
                    "enabled": enabled,
                    "clone_url": clone_url,
                    "token_env": token_env,
                    "webhook_secret_env": webhook_secret_env,
                    "api_base_url": api_base_url,
                    "index_enabled": bool(index_enabled),
                    "index_history_depth": index_history_depth,
                    "index_max_snapshots": index_max_snapshots,
                },
            )
            .returning(Repo)
        )
        async with self._open_session() as session, session.begin():
            rows = (await session.execute(stmt)).scalars().all()
            if not rows:
                raise RuntimeError(f"Failed to register repository '{norm_slug}'.")
            rec = _repo_model_to_record(rows[0])
            await self._emit_notify(
                session, "repo_updated", {"repo_id": rec.id, "slug": rec.slug, "enabled": rec.enabled}
            )
        return rec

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
        return _repo_model_to_record(rows[0])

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
            ins_result = cast(CursorResult[Any], await session.execute(stmt))
            if int(ins_result.rowcount or 0) > 0:
                await self._emit_notify(
                    session,
                    "ticket_updated",
                    {"ticket_id": ticket_id, "repo_id": repo_id, "state": state},
                )
            rows = (await session.execute(fetch_stmt)).scalars().all()
        if not rows:
            raise RuntimeError(f"Failed to load ticket {ticket_id} after upsert.")
        return _ticket_model_to_record(rows[0])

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
            await self._emit_notify(
                session,
                "ticket_updated",
                {"ticket_id": ticket_id, "state": state, "pr_number": pr_number},
            )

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
            await self._emit_notify(
                session,
                "pr_merged" if merged else "pr_closed",
                {"repo_id": repo_id, "pr_number": pr_number, "ticket_ids": ticket_ids},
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
        agent_profile_id: int | None = None,
        agent_version: int | None = None,
        mcp_snapshot: Mapping[str, Any] | None = None,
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
                agent_profile_id=agent_profile_id,
                agent_version=agent_version,
                mcp_snapshot=dict(mcp_snapshot) if mcp_snapshot is not None else None,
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
        values: dict[str, Any] = {
            "repo_id": repo_id,
            "wave_branch": wave_branch,
            "state": state,
            "ticket_ids": [int(t) for t in ticket_ids],
        }
        if state == "merged":
            values["merged_at"] = func.now()
        stmt = pg_insert(WaveBatch).values(**values).returning(col(WaveBatch.id))
        async with self._open_session() as session, session.begin():
            batch_id = int((await session.execute(stmt)).scalar_one())
            await self._emit_notify(
                session,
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
        values: dict[str, Any] = {"state": state}
        if ticket_ids is not None:
            values["ticket_ids"] = [int(t) for t in ticket_ids]
        if merged or state == "merged":
            values["merged_at"] = func.now()
        stmt = update(WaveBatch).where(col(WaveBatch.id) == batch_id).values(**values).returning(WaveBatch)
        async with self._open_session() as session, session.begin():
            rows = (await session.execute(stmt)).scalars().all()
            if not rows:
                raise KeyError(f"Wave batch {batch_id} not found.")
            record = _wave_batch_model_to_record(rows[0])
            await self._emit_notify(
                session,
                "wave_updated",
                {"batch_id": record.id, "repo_id": record.repo_id, "state": record.state},
            )
        return record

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

            await self._emit_notify(
                session,
                "locks_changed",
                {"repo_id": repo_id, "ticket_id": ticket_id, "acquired": not conflicting_tickets},
            )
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
            released = int(result.rowcount or 0)
            if released > 0:
                await self._emit_notify(
                    session,
                    "locks_released",
                    {"repo_id": repo_id, "ticket_id": ticket_id, "released_count": released},
                )
        return released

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
            await self._emit_notify(session, "spec_approved", {"ticket_id": ticket_id, "actor": approved_by})

    async def update_ticket_state(self, ticket_id: int, state: TicketState) -> None:
        values: dict[str, Any] = {"state": state, "updated_at": func.now()}
        if state == "merged":
            values["merged_at"] = func.coalesce(col(Ticket.merged_at), func.now())
        stmt = update(Ticket).where(col(Ticket.id) == ticket_id).values(**values)
        async with self._open_session() as session, session.begin():
            result = cast(CursorResult[Any], await session.execute(stmt))
            if int(result.rowcount or 0) == 0:
                raise KeyError(f"Ticket {ticket_id} not found.")
            await self._emit_notify(session, "ticket_updated", {"ticket_id": ticket_id, "state": state})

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
            await self._emit_notify(
                session,
                event_type,
                {"ticket_id": ticket_id, "actor": actor, "event_type": event_type},
            )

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
                record = _ticket_model_to_record(row)
                await self._emit_notify(
                    session,
                    "ticket_created",
                    {"ticket_id": record.id, "repo_id": repo_id, "state": "queued"},
                )
        except IntegrityError as exc:
            orig = getattr(exc, "orig", None)
            sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
            msg = str(orig or exc).lower()
            if sqlstate == "23503" or "foreign key" in msg:
                raise KeyError(f"Referenced repository or parent ticket does not exist for repo_id={repo_id}.") from exc
            if sqlstate == "23505" or "unique" in msg or "duplicate key" in msg:
                raise ValueError(f"Ticket {ticket_id or ''} already exists.") from exc
            raise
        return record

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
            claimed = int(result.rowcount or 0) > 0
            if claimed:
                await self._emit_notify(session, "spec_approved", {"ticket_id": ticket_id, "actor": approved_by})
        return claimed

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
                record = _ticket_model_to_record(rows[0])
                await self._emit_notify(
                    session,
                    "ticket_retried",
                    {"ticket_id": record.id, "repo_id": record.repo_id, "state": "queued"},
                )
                return record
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
                record = _ticket_model_to_record(updated_rows[0])
                await self._emit_notify(
                    session,
                    "ticket_flags_updated",
                    {"ticket_id": record.id, "repo_id": record.repo_id},
                )
                return record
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

    async def get_circuit_breaker(self, breaker_key: str = DEFAULT_BREAKER_KEY) -> CircuitBreakerRecord:
        key = breaker_key.strip() or DEFAULT_BREAKER_KEY
        stmt = select(CircuitBreakerState).where(col(CircuitBreakerState.breaker_key) == key).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        if not rows:
            return CircuitBreakerRecord(breaker_key=key)
        return _circuit_breaker_model_to_record(rows[0])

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
        clean_reason = reason[:300] if reason is not None else None
        clean_actor = updated_by[:120] if updated_by is not None else None
        stmt = (
            pg_insert(CircuitBreakerState)
            .values(
                breaker_key=key,
                state=validated_state,
                manual_override=bool(manual_override),
                failure_rate=rate,
                reason=clean_reason,
                updated_by=clean_actor,
            )
            .on_conflict_do_update(
                index_elements=["breaker_key"],
                set_={
                    "state": validated_state,
                    "manual_override": bool(manual_override),
                    "failure_rate": rate,
                    "reason": clean_reason,
                    "updated_by": clean_actor,
                    "updated_at": func.now(),
                },
            )
            .returning(CircuitBreakerState)
        )
        async with self._open_session() as session, session.begin():
            rows = (await session.execute(stmt)).scalars().all()
            if rows:
                record = _circuit_breaker_model_to_record(rows[0])
            else:
                record = CircuitBreakerRecord(
                    breaker_key=key,
                    state=validated_state,
                    manual_override=bool(manual_override),
                    failure_rate=rate,
                    reason=clean_reason,
                    updated_by=clean_actor,
                    updated_at=_utc_now(),
                )
            await self._emit_notify(
                session,
                "circuit_breaker_changed",
                {
                    "breaker_key": record.breaker_key,
                    "state": record.state,
                    "manual_override": record.manual_override,
                    "failure_rate": round(record.failure_rate, 4),
                    "reason": record.reason,
                    "updated_by": record.updated_by,
                    "updated_at": record.updated_at.isoformat() if record.updated_at else None,
                },
            )
        return record

    async def is_dispatch_allowed(self, breaker_key: str = DEFAULT_BREAKER_KEY) -> bool:
        rec = await self.get_circuit_breaker(breaker_key)
        return rec.state != "open"

    # --- Settings, repos, providers, harnesses ---

    async def ensure_default_settings(self, **defaults: Any) -> FactorySettingsRecord:
        mode = _validate_deployment_mode(str(defaults.get("deployment_mode", "full")))
        raw_ric = defaults.get("remote_index_config")
        stmt = (
            pg_insert(FactorySettings)
            .values(
                id=1,
                factory_name=str(defaults.get("factory_name", "eidos-factory")),
                setup_completed=bool(defaults.get("setup_completed", False)),
                deployment_mode=mode,
                remote_index_config=dict(raw_ric) if isinstance(raw_ric, Mapping) else {},
                base_ref=str(defaults.get("base_ref", "origin/main")),
                strict_drift=bool(defaults.get("strict_drift", True)),
                fail_on_warnings=bool(defaults.get("fail_on_warnings", True)),
                spec_approval=dict(defaults.get("spec_approval") or {}),
                protected_paths=list(defaults.get("protected_paths") or ()),
                merge_policy=dict(defaults.get("merge_policy") or {}),
                temporal_address=str(defaults.get("temporal_address", "localhost:7233")),
                temporal_namespace=str(defaults.get("temporal_namespace", "default")),
                temporal_task_queue=str(defaults.get("temporal_task_queue", "eidos-factory")),
                holdout=dict(defaults["holdout"]) if isinstance(defaults.get("holdout"), Mapping) else None,
                allowed_egress_hosts=list(defaults.get("allowed_egress_hosts") or ()),
                updated_by="system:seed",
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        fetch_stmt = select(FactorySettings).where(col(FactorySettings.id) == 1).limit(1)
        async with self._open_session() as session, session.begin():
            await session.execute(stmt)
            rows = (await session.execute(fetch_stmt)).scalars().all()
        if not rows:
            raise RuntimeError("Failed to initialize singleton factory_settings row.")
        return _settings_model_to_record(rows[0])

    async def get_factory_settings(self) -> FactorySettingsRecord | None:
        stmt = select(FactorySettings).where(col(FactorySettings.id) == 1).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        if not rows:
            return None
        return _settings_model_to_record(rows[0])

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
        values: dict[str, Any] = {"updated_by": actor[:120], "updated_at": func.now()}
        if factory_name is not None:
            values["factory_name"] = factory_name
        if setup_completed is not None:
            values["setup_completed"] = bool(setup_completed)
        if deployment_mode is not None:
            values["deployment_mode"] = _validate_deployment_mode(deployment_mode)
        if remote_index_config is not None:
            values["remote_index_config"] = dict(remote_index_config)
        if base_ref is not None:
            values["base_ref"] = base_ref
        if strict_drift is not None:
            values["strict_drift"] = bool(strict_drift)
        if fail_on_warnings is not None:
            values["fail_on_warnings"] = bool(fail_on_warnings)
        if spec_approval is not None:
            values["spec_approval"] = dict(spec_approval)
        if protected_paths is not None:
            values["protected_paths"] = list(protected_paths)
        if merge_policy is not None:
            values["merge_policy"] = dict(merge_policy)
        if temporal_address is not None:
            values["temporal_address"] = temporal_address
        if temporal_namespace is not None:
            values["temporal_namespace"] = temporal_namespace
        if temporal_task_queue is not None:
            values["temporal_task_queue"] = temporal_task_queue
        if clear_holdout:
            values["holdout"] = None
        elif holdout is not None:
            values["holdout"] = dict(holdout)
        if allowed_egress_hosts is not None:
            values["allowed_egress_hosts"] = list(allowed_egress_hosts)
        async with self._open_session() as session, session.begin():
            await session.execute(pg_insert(FactorySettings).values(id=1).on_conflict_do_nothing(index_elements=["id"]))
            rows = (
                (
                    await session.execute(
                        update(FactorySettings)
                        .where(col(FactorySettings.id) == 1)
                        .values(**values)
                        .returning(FactorySettings)
                    )
                )
                .scalars()
                .all()
            )
            record = _settings_model_to_record(rows[0])
            await self._emit_notify(
                session,
                "settings_updated",
                {
                    "setup_completed": record.setup_completed,
                    "deployment_mode": record.deployment_mode,
                    "actor": actor[:120],
                },
            )
        return record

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
        values: dict[str, Any] = {}
        if forge is not None:
            values["forge"] = forge
        if default_branch is not None:
            values["default_branch"] = default_branch
        if enabled is not None:
            values["enabled"] = bool(enabled)
        if clear_clone_url:
            values["clone_url"] = None
        elif clone_url is not None:
            values["clone_url"] = clone_url
        if clear_token_env:
            values["token_env"] = None
        elif token_env is not None:
            values["token_env"] = token_env
        if clear_webhook_secret_env:
            values["webhook_secret_env"] = None
        elif webhook_secret_env is not None:
            values["webhook_secret_env"] = webhook_secret_env
        if clear_api_base_url:
            values["api_base_url"] = None
        elif api_base_url is not None:
            values["api_base_url"] = api_base_url
        if index_enabled is not None:
            values["index_enabled"] = bool(index_enabled)
        if clear_index_history_depth:
            values["index_history_depth"] = None
        elif index_history_depth is not None:
            values["index_history_depth"] = index_history_depth
        if clear_index_max_snapshots:
            values["index_max_snapshots"] = None
        elif index_max_snapshots is not None:
            values["index_max_snapshots"] = index_max_snapshots
        async with self._open_session() as session, session.begin():
            if not values:
                existing = (await session.execute(select(Repo).where(col(Repo.id) == repo_id))).scalars().first()
                if existing is None:
                    raise KeyError(f"Repository {repo_id} not found.")
                return _repo_model_to_record(existing)
            rows = (
                (await session.execute(update(Repo).where(col(Repo.id) == repo_id).values(**values).returning(Repo)))
                .scalars()
                .all()
            )
            if not rows:
                raise KeyError(f"Repository {repo_id} not found.")
            rec = _repo_model_to_record(rows[0])
            await self._emit_notify(
                session,
                "repo_updated",
                {"repo_id": rec.id, "slug": rec.slug, "enabled": rec.enabled, "actor": actor[:120]},
            )
        return rec

    async def delete_repo(self, repo_id: int, *, actor: str = "system") -> bool:
        try:
            async with self._open_session() as session, session.begin():
                result = cast(CursorResult[Any], await session.execute(delete(Repo).where(col(Repo.id) == repo_id)))
                if int(result.rowcount or 0) == 0:
                    return False
                await self._emit_notify(
                    session, "repo_updated", {"repo_id": repo_id, "deleted": True, "actor": actor[:120]}
                )
                return True
        except IntegrityError as exc:
            raise ValueError(f"Repository {repo_id} has dependent tickets or waves and cannot be deleted.") from exc

    async def list_providers(self, *, include_disabled: bool = True) -> list[ProviderConfigRecord]:
        stmt = select(ProviderConfigRow).order_by(col(ProviderConfigRow.name).asc())
        if not include_disabled:
            stmt = stmt.where(col(ProviderConfigRow.enabled).is_(True))
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_provider_model_to_record(r) for r in rows]

    async def get_provider(self, name: str) -> ProviderConfigRecord | None:
        stmt = select(ProviderConfigRow).where(col(ProviderConfigRow.name) == name).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return _provider_model_to_record(rows[0]) if rows else None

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
        stmt = (
            pg_insert(ProviderConfigRow)
            .values(
                name=name,
                api_key_env=api_key_env,
                max_concurrent_runs=max_concurrent_runs,
                backoff_max_retries=backoff_max_retries,
                enabled=bool(enabled),
                updated_by=actor[:120],
            )
            .on_conflict_do_update(
                index_elements=["name"],
                set_={
                    "api_key_env": api_key_env,
                    "max_concurrent_runs": max_concurrent_runs,
                    "backoff_max_retries": backoff_max_retries,
                    "enabled": bool(enabled),
                    "updated_by": actor[:120],
                    "updated_at": func.now(),
                },
            )
            .returning(ProviderConfigRow)
        )
        async with self._open_session() as session, session.begin():
            rows = (await session.execute(stmt)).scalars().all()
            rec = _provider_model_to_record(rows[0])
            await self._emit_notify(
                session,
                "provider_updated",
                {
                    "provider": rec.name,
                    "enabled": rec.enabled,
                    "max_concurrent_runs": rec.max_concurrent_runs,
                    "actor": actor[:120],
                },
            )
        return rec

    async def delete_provider(self, name: str, *, actor: str = "system") -> bool:
        try:
            async with self._open_session() as session, session.begin():
                result = cast(
                    CursorResult[Any],
                    await session.execute(delete(ProviderConfigRow).where(col(ProviderConfigRow.name) == name)),
                )
                if int(result.rowcount or 0) == 0:
                    return False
                await self._emit_notify(
                    session,
                    "provider_updated",
                    {"provider": name, "deleted": True, "actor": actor[:120]},
                )
                return True
        except IntegrityError as exc:
            raise ValueError(f"Provider '{name}' is referenced by one or more agent profiles.") from exc

    async def ensure_default_harness(
        self,
        *,
        name: HarnessName,
        image: str,
        default_timeout_seconds: int = 1800,
        max_turns_per_stage: int = 40,
        enabled: bool = True,
    ) -> HarnessConfigRecord:
        stmt = (
            pg_insert(HarnessConfigRow)
            .values(
                name=name,
                image=image,
                default_timeout_seconds=default_timeout_seconds,
                max_turns_per_stage=max_turns_per_stage,
                enabled=bool(enabled),
                updated_by="system:seed",
            )
            .on_conflict_do_nothing(index_elements=["name"])
        )
        fetch_stmt = select(HarnessConfigRow).where(col(HarnessConfigRow.name) == name).limit(1)
        async with self._open_session() as session, session.begin():
            await session.execute(stmt)
            rows = (await session.execute(fetch_stmt)).scalars().all()
        if not rows:
            raise RuntimeError(f"Failed to seed harness '{name}'.")
        return _harness_model_to_record(rows[0])

    async def list_harnesses(self, *, include_disabled: bool = True) -> list[HarnessConfigRecord]:
        stmt = select(HarnessConfigRow).order_by(col(HarnessConfigRow.name).asc())
        if not include_disabled:
            stmt = stmt.where(col(HarnessConfigRow.enabled).is_(True))
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_harness_model_to_record(r) for r in rows]

    async def get_harness(self, name: HarnessName) -> HarnessConfigRecord | None:
        stmt = select(HarnessConfigRow).where(col(HarnessConfigRow.name) == name).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return _harness_model_to_record(rows[0]) if rows else None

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
        values: dict[str, Any] = {"updated_by": actor[:120], "updated_at": func.now()}
        if image is not None:
            values["image"] = image
        if default_timeout_seconds is not None:
            values["default_timeout_seconds"] = default_timeout_seconds
        if max_turns_per_stage is not None:
            values["max_turns_per_stage"] = max_turns_per_stage
        if enabled is not None:
            values["enabled"] = bool(enabled)
        async with self._open_session() as session, session.begin():
            rows = (
                (
                    await session.execute(
                        update(HarnessConfigRow)
                        .where(col(HarnessConfigRow.name) == name)
                        .values(**values)
                        .returning(HarnessConfigRow)
                    )
                )
                .scalars()
                .all()
            )
            if not rows:
                raise KeyError(f"Harness '{name}' not found.")
            rec = _harness_model_to_record(rows[0])
            await self._emit_notify(
                session,
                "harness_updated",
                {"harness": rec.name, "enabled": rec.enabled, "actor": actor[:120]},
            )
        return rec

    # --- HTTP-only MCP servers & revisions ---

    async def _insert_revision_and_audit(
        self,
        session: Any,
        *,
        entity_kind: RevisionEntityKind,
        entity_id: int,
        version: int,
        snapshot: dict[str, Any],
        change_summary: str,
        actor: str,
        event_type: str,
        audit_payload: Mapping[str, Any],
    ) -> None:
        await session.execute(
            pg_insert(AgentProfileRevision).values(
                entity_kind=entity_kind,
                entity_id=entity_id,
                version=version,
                snapshot=snapshot,
                change_summary=change_summary[:300],
                changed_by=actor[:120],
            )
        )
        await session.execute(
            pg_insert(AuditEvent).values(
                ticket_id=None,
                actor=actor[:120],
                event_type=event_type,
                payload=dict(audit_payload),
            )
        )

    async def list_mcp_servers(self, *, include_disabled: bool = True) -> list[McpServerRecord]:
        stmt = select(McpServer).order_by(col(McpServer.id).asc())
        if not include_disabled:
            stmt = stmt.where(col(McpServer.enabled).is_(True))
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_mcp_model_to_record(r) for r in rows]

    async def get_mcp_server(self, mcp_id: int) -> McpServerRecord | None:
        stmt = select(McpServer).where(col(McpServer.id) == mcp_id).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return _mcp_model_to_record(rows[0]) if rows else None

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
        try:
            async with self._open_session() as session, session.begin():
                rows = (
                    (
                        await session.execute(
                            pg_insert(McpServer)
                            .values(
                                slug=norm_slug,
                                display_name=display_name,
                                transport=transport,
                                url=url,
                                allow_private_host=bool(allow_private_host),
                                auth_header_name=auth_header_name,
                                auth_token_env=auth_token_env,
                                risk_level=risk_level,
                                declared_tools=list(declared_tools),
                                version=1,
                                enabled=bool(enabled),
                            )
                            .returning(McpServer)
                        )
                    )
                    .scalars()
                    .all()
                )
                rec = _mcp_model_to_record(rows[0])
                await self._insert_revision_and_audit(
                    session,
                    entity_kind="mcp_server",
                    entity_id=rec.id,
                    version=1,
                    snapshot=mcp_snapshot_dict(rec),
                    change_summary=change_summary,
                    actor=actor,
                    event_type="mcp_server_created",
                    audit_payload={"mcp_id": rec.id, "slug": rec.slug, "version": 1},
                )
                await self._emit_notify(session, "mcp_updated", {"mcp_id": rec.id, "slug": rec.slug, "version": 1})
                return rec
        except IntegrityError as exc:
            msg = str(exc.orig)
            if "mcp_servers_slug_key" in msg or "unique" in msg.lower():
                raise ValueError(f"MCP server slug '{norm_slug}' already exists.") from exc
            raise ValueError("MCP server violates database constraints.") from exc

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
        async with self._open_session() as session, session.begin():
            existing = (
                (await session.execute(select(McpServer).where(col(McpServer.id) == mcp_id).with_for_update()))
                .scalars()
                .first()
            )
            if existing is None:
                raise KeyError(f"MCP server {mcp_id} not found.")
            new_version = int(existing.version) + 1
            values: dict[str, Any] = {"version": new_version, "updated_at": func.now()}
            if display_name is not None:
                values["display_name"] = display_name
            if transport is not None:
                values["transport"] = transport
            if url is not None:
                values["url"] = url
            if allow_private_host is not None:
                values["allow_private_host"] = bool(allow_private_host)
            if clear_auth_header:
                values["auth_header_name"] = None
            elif auth_header_name is not None:
                values["auth_header_name"] = auth_header_name
            if clear_auth_token_env:
                values["auth_token_env"] = None
            elif auth_token_env is not None:
                values["auth_token_env"] = auth_token_env
            if risk_level is not None:
                values["risk_level"] = risk_level
            if declared_tools is not None:
                values["declared_tools"] = list(declared_tools)
            if enabled is not None:
                values["enabled"] = bool(enabled)
            rows = (
                (
                    await session.execute(
                        update(McpServer).where(col(McpServer.id) == mcp_id).values(**values).returning(McpServer)
                    )
                )
                .scalars()
                .all()
            )
            rec = _mcp_model_to_record(rows[0])
            await self._insert_revision_and_audit(
                session,
                entity_kind="mcp_server",
                entity_id=rec.id,
                version=new_version,
                snapshot=mcp_snapshot_dict(rec),
                change_summary=change_summary,
                actor=actor,
                event_type="mcp_server_updated",
                audit_payload={
                    "mcp_id": rec.id,
                    "slug": rec.slug,
                    "version": new_version,
                    "summary": change_summary[:200],
                },
            )
            await self._emit_notify(
                session, "mcp_updated", {"mcp_id": rec.id, "slug": rec.slug, "version": new_version}
            )
            return rec

    async def delete_mcp_server(self, mcp_id: int, *, actor: str = "system") -> bool:
        try:
            async with self._open_session() as session, session.begin():
                rows = (
                    (
                        await session.execute(
                            delete(McpServer).where(col(McpServer.id) == mcp_id).returning(col(McpServer.slug))
                        )
                    )
                    .scalars()
                    .all()
                )
                if not rows:
                    return False
                await session.execute(
                    pg_insert(AuditEvent).values(
                        ticket_id=None,
                        actor=actor[:120],
                        event_type="mcp_server_deleted",
                        payload={"mcp_id": mcp_id, "slug": str(rows[0])},
                    )
                )
                await self._emit_notify(session, "mcp_updated", {"mcp_id": mcp_id, "deleted": True})
                return True
        except IntegrityError as exc:
            raise ValueError(f"MCP server {mcp_id} is attached to one or more agent profiles.") from exc

    async def list_revisions(self, entity_kind: RevisionEntityKind, entity_id: int) -> list[RevisionRecord]:
        stmt = (
            select(AgentProfileRevision)
            .where(
                col(AgentProfileRevision.entity_kind) == entity_kind,
                col(AgentProfileRevision.entity_id) == entity_id,
            )
            .order_by(col(AgentProfileRevision.version).desc())
        )
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_revision_model_to_record(r) for r in rows]

    async def rollback_mcp_server(
        self,
        mcp_id: int,
        *,
        target_version: int,
        actor: str = "system",
    ) -> McpServerRecord:
        async with self._open_session() as session, session.begin():
            existing = (
                (await session.execute(select(McpServer).where(col(McpServer.id) == mcp_id).with_for_update()))
                .scalars()
                .first()
            )
            if existing is None:
                raise KeyError(f"MCP server {mcp_id} not found.")
            rev = (
                (
                    await session.execute(
                        select(AgentProfileRevision).where(
                            col(AgentProfileRevision.entity_kind) == "mcp_server",
                            col(AgentProfileRevision.entity_id) == mcp_id,
                            col(AgentProfileRevision.version) == target_version,
                        )
                    )
                )
                .scalars()
                .first()
            )
            if rev is None:
                raise KeyError(f"MCP server {mcp_id} revision {target_version} not found.")
            snap = dict(rev.snapshot or {})
            new_version = int(existing.version) + 1
            rows = (
                (
                    await session.execute(
                        update(McpServer)
                        .where(col(McpServer.id) == mcp_id)
                        .values(
                            display_name=str(snap["display_name"]),
                            transport=str(snap["transport"]),
                            url=str(snap["url"]),
                            allow_private_host=bool(snap.get("allow_private_host", False)),
                            auth_header_name=snap.get("auth_header_name"),
                            auth_token_env=snap.get("auth_token_env"),
                            risk_level=str(snap.get("risk_level", "read_only")),
                            declared_tools=list(snap.get("declared_tools") or ()),
                            enabled=bool(snap.get("enabled", True)),
                            version=new_version,
                            updated_at=func.now(),
                        )
                        .returning(McpServer)
                    )
                )
                .scalars()
                .all()
            )
            rec = _mcp_model_to_record(rows[0])
            await self._insert_revision_and_audit(
                session,
                entity_kind="mcp_server",
                entity_id=rec.id,
                version=new_version,
                snapshot=mcp_snapshot_dict(rec),
                change_summary=f"Rolled back to version {target_version}",
                actor=actor,
                event_type="mcp_server_rolled_back",
                audit_payload={"mcp_id": rec.id, "target_version": target_version, "version": new_version},
            )
            await self._emit_notify(
                session, "mcp_updated", {"mcp_id": rec.id, "slug": rec.slug, "version": new_version}
            )
            return rec

    # --- Agent profiles, bindings & revisions ---

    async def _load_agent_mcps(self, session: Any, agent_ids: Sequence[int]) -> dict[int, list[AgentProfileMcp]]:
        if not agent_ids:
            return {}
        out: dict[int, list[AgentProfileMcp]] = {}
        for chunk in batched(agent_ids, 5000, strict=False):
            stmt = select(AgentProfileMcp).where(col(AgentProfileMcp.agent_profile_id).in_(chunk))
            for binding in (await session.execute(stmt)).scalars().all():
                out.setdefault(int(binding.agent_profile_id), []).append(binding)
        return out

    async def list_agent_profiles(self, *, include_disabled: bool = True) -> list[AgentProfileRecord]:
        stmt = select(AgentProfile).order_by(col(AgentProfile.id).asc())
        if not include_disabled:
            stmt = stmt.where(col(AgentProfile.enabled).is_(True))
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
            mcps_by_agent = await self._load_agent_mcps(session, [int(r.id or 0) for r in rows])
        return [_agent_model_to_record(r, mcps_by_agent.get(int(r.id or 0), ())) for r in rows]

    async def get_agent_profile(self, agent_id: int) -> AgentProfileRecord | None:
        stmt = select(AgentProfile).where(col(AgentProfile.id) == agent_id).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
            if not rows:
                return None
            mcps_by_agent = await self._load_agent_mcps(session, [agent_id])
        return _agent_model_to_record(rows[0], mcps_by_agent.get(agent_id, ()))

    async def _replace_agent_mcps(
        self, session: Any, agent_id: int, mcps: Sequence[AgentMcpBinding]
    ) -> list[AgentMcpBinding]:
        await session.execute(delete(AgentProfileMcp).where(col(AgentProfileMcp.agent_profile_id) == agent_id))
        dedup = sorted({b.mcp_server_id: b for b in mcps}.values(), key=lambda b: b.mcp_server_id)
        for b in dedup:
            await session.execute(
                pg_insert(AgentProfileMcp).values(
                    agent_profile_id=agent_id,
                    mcp_server_id=b.mcp_server_id,
                    allowed_tools=list(b.allowed_tools),
                )
            )
        return dedup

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
        try:
            async with self._open_session() as session, session.begin():
                rows = (
                    (
                        await session.execute(
                            pg_insert(AgentProfile)
                            .values(
                                slug=norm_slug,
                                display_name=display_name,
                                role=role,
                                harness_name=harness_name,
                                provider_name=provider_name,
                                model=model,
                                max_concurrent_runs=max_concurrent_runs,
                                prompt_body=prompt_body,
                                allowed_builtins=list(allowed_builtins),
                                allowed_tool_kinds=list(allowed_tool_kinds),
                                version=1,
                                enabled=bool(enabled),
                            )
                            .returning(AgentProfile)
                        )
                    )
                    .scalars()
                    .all()
                )
                agent_row = rows[0]
                dedup = await self._replace_agent_mcps(session, int(agent_row.id or 0), mcps)
                rec = _agent_model_to_record(agent_row, dedup)
                await self._insert_revision_and_audit(
                    session,
                    entity_kind="agent_profile",
                    entity_id=rec.id,
                    version=1,
                    snapshot=agent_snapshot_dict(rec),
                    change_summary=change_summary,
                    actor=actor,
                    event_type="agent_profile_created",
                    audit_payload={"agent_id": rec.id, "slug": rec.slug, "role": rec.role, "version": 1},
                )
                await self._emit_notify(session, "agent_updated", {"agent_id": rec.id, "slug": rec.slug, "version": 1})
                return rec
        except IntegrityError as exc:
            msg = str(exc.orig)
            if "agent_profiles_slug_key" in msg or "unique" in msg.lower():
                raise ValueError(f"Agent profile slug '{norm_slug}' already exists.") from exc
            raise ValueError("Agent profile references a missing harness, provider, or MCP server.") from exc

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
        try:
            async with self._open_session() as session, session.begin():
                existing = (
                    (
                        await session.execute(
                            select(AgentProfile).where(col(AgentProfile.id) == agent_id).with_for_update()
                        )
                    )
                    .scalars()
                    .first()
                )
                if existing is None:
                    raise KeyError(f"Agent profile {agent_id} not found.")
                new_version = int(existing.version) + 1
                values: dict[str, Any] = {"version": new_version, "updated_at": func.now()}
                if display_name is not None:
                    values["display_name"] = display_name
                if role is not None:
                    values["role"] = role
                if harness_name is not None:
                    values["harness_name"] = harness_name
                if clear_provider:
                    values["provider_name"] = None
                elif provider_name is not None:
                    values["provider_name"] = provider_name
                if clear_model:
                    values["model"] = None
                elif model is not None:
                    values["model"] = model
                if max_concurrent_runs is not None:
                    values["max_concurrent_runs"] = max_concurrent_runs
                if prompt_body is not None:
                    values["prompt_body"] = prompt_body
                if allowed_builtins is not None:
                    values["allowed_builtins"] = list(allowed_builtins)
                if allowed_tool_kinds is not None:
                    values["allowed_tool_kinds"] = list(allowed_tool_kinds)
                if enabled is not None:
                    values["enabled"] = bool(enabled)
                rows = (
                    (
                        await session.execute(
                            update(AgentProfile)
                            .where(col(AgentProfile.id) == agent_id)
                            .values(**values)
                            .returning(AgentProfile)
                        )
                    )
                    .scalars()
                    .all()
                )
                if mcps is not None:
                    bindings: Sequence[AgentProfileMcp | AgentMcpBinding] = await self._replace_agent_mcps(
                        session, agent_id, mcps
                    )
                else:
                    mcps_by_agent = await self._load_agent_mcps(session, [agent_id])
                    bindings = mcps_by_agent.get(agent_id, ())
                rec = _agent_model_to_record(rows[0], bindings)
                await self._insert_revision_and_audit(
                    session,
                    entity_kind="agent_profile",
                    entity_id=rec.id,
                    version=new_version,
                    snapshot=agent_snapshot_dict(rec),
                    change_summary=change_summary,
                    actor=actor,
                    event_type="agent_profile_updated",
                    audit_payload={
                        "agent_id": rec.id,
                        "slug": rec.slug,
                        "version": new_version,
                        "summary": change_summary[:200],
                    },
                )
                await self._emit_notify(
                    session, "agent_updated", {"agent_id": rec.id, "slug": rec.slug, "version": new_version}
                )
                return rec
        except IntegrityError as exc:
            msg = str(exc.orig)
            if "unique" in msg.lower():
                raise ValueError(f"Agent profile {agent_id} update violates uniqueness constraint.") from exc
            raise ValueError(
                f"Agent profile {agent_id} references a missing harness, provider, or MCP server."
            ) from exc

    async def delete_agent_profile(self, agent_id: int, *, actor: str = "system") -> bool:
        try:
            async with self._open_session() as session, session.begin():
                rows = (
                    (
                        await session.execute(
                            delete(AgentProfile)
                            .where(col(AgentProfile.id) == agent_id)
                            .returning(col(AgentProfile.slug))
                        )
                    )
                    .scalars()
                    .all()
                )
                if not rows:
                    return False
                await session.execute(
                    pg_insert(AuditEvent).values(
                        ticket_id=None,
                        actor=actor[:120],
                        event_type="agent_profile_deleted",
                        payload={"agent_id": agent_id, "slug": str(rows[0])},
                    )
                )
                await self._emit_notify(session, "agent_updated", {"agent_id": agent_id, "deleted": True})
                return True
        except IntegrityError as exc:
            raise ValueError(f"Agent profile {agent_id} is referenced by one or more allocation rules.") from exc

    async def rollback_agent_profile(
        self,
        agent_id: int,
        *,
        target_version: int,
        actor: str = "system",
    ) -> AgentProfileRecord:
        try:
            async with self._open_session() as session, session.begin():
                existing = (
                    (
                        await session.execute(
                            select(AgentProfile).where(col(AgentProfile.id) == agent_id).with_for_update()
                        )
                    )
                    .scalars()
                    .first()
                )
                if existing is None:
                    raise KeyError(f"Agent profile {agent_id} not found.")
                rev = (
                    (
                        await session.execute(
                            select(AgentProfileRevision).where(
                                col(AgentProfileRevision.entity_kind) == "agent_profile",
                                col(AgentProfileRevision.entity_id) == agent_id,
                                col(AgentProfileRevision.version) == target_version,
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if rev is None:
                    raise KeyError(f"Agent profile {agent_id} revision {target_version} not found.")
                snap = dict(rev.snapshot or {})
                new_version = int(existing.version) + 1
                rows = (
                    (
                        await session.execute(
                            update(AgentProfile)
                            .where(col(AgentProfile.id) == agent_id)
                            .values(
                                display_name=str(snap["display_name"]),
                                role=str(snap["role"]),
                                harness_name=str(snap["harness_name"]),
                                provider_name=snap.get("provider_name"),
                                model=snap.get("model"),
                                max_concurrent_runs=int(snap["max_concurrent_runs"]),
                                prompt_body=str(snap["prompt_body"]),
                                allowed_builtins=list(snap.get("allowed_builtins") or ()),
                                allowed_tool_kinds=list(snap.get("allowed_tool_kinds") or ()),
                                enabled=bool(snap.get("enabled", True)),
                                version=new_version,
                                updated_at=func.now(),
                            )
                            .returning(AgentProfile)
                        )
                    )
                    .scalars()
                    .all()
                )
                bindings = [
                    AgentMcpBinding(
                        mcp_server_id=int(b["mcp_server_id"]),
                        allowed_tools=tuple(b.get("allowed_tools") or ()),
                    )
                    for b in (snap.get("mcps") or ())
                ]
                dedup = await self._replace_agent_mcps(session, agent_id, bindings)
                rec = _agent_model_to_record(rows[0], dedup)
                await self._insert_revision_and_audit(
                    session,
                    entity_kind="agent_profile",
                    entity_id=rec.id,
                    version=new_version,
                    snapshot=agent_snapshot_dict(rec),
                    change_summary=f"Rolled back to version {target_version}",
                    actor=actor,
                    event_type="agent_profile_rolled_back",
                    audit_payload={"agent_id": rec.id, "target_version": target_version, "version": new_version},
                )
                await self._emit_notify(
                    session, "agent_updated", {"agent_id": rec.id, "slug": rec.slug, "version": new_version}
                )
                return rec
        except IntegrityError as exc:
            raise ValueError(
                f"Cannot rollback agent profile {agent_id}: referenced provider/harness/MCP missing."
            ) from exc

    # --- Allocation rules & utilization ---

    async def list_allocation_rules(
        self,
        *,
        stage: AllocationStage | None = None,
        repo_id: int | None = None,
        include_disabled: bool = True,
    ) -> list[AllocationRuleRecord]:
        stmt = select(AllocationRule).order_by(col(AllocationRule.priority).asc(), col(AllocationRule.id).asc())
        if not include_disabled:
            stmt = stmt.where(col(AllocationRule.enabled).is_(True))
        if stage is not None:
            stmt = stmt.where(col(AllocationRule.stage) == stage)
        if repo_id is not None:
            stmt = stmt.where(col(AllocationRule.repo_id) == repo_id)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_allocation_model_to_record(r) for r in rows]

    async def get_allocation_rule(self, rule_id: int) -> AllocationRuleRecord | None:
        stmt = select(AllocationRule).where(col(AllocationRule.id) == rule_id).limit(1)
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return _allocation_model_to_record(rows[0]) if rows else None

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
        try:
            async with self._open_session() as session, session.begin():
                rows = (
                    (
                        await session.execute(
                            pg_insert(AllocationRule)
                            .values(
                                repo_id=repo_id,
                                mode=mode,
                                stage=stage,
                                domain_tag=domain_tag,
                                label_tag=label_tag,
                                priority=priority,
                                agent_profile_id=agent_profile_id,
                                enabled=bool(enabled),
                            )
                            .returning(AllocationRule)
                        )
                    )
                    .scalars()
                    .all()
                )
                rec = _allocation_model_to_record(rows[0])
                await self._emit_notify(
                    session, "allocation_updated", {"rule_id": rec.id, "stage": rec.stage, "actor": actor[:120]}
                )
                return rec
        except IntegrityError as exc:
            raise KeyError("Referenced repository or agent profile not found.") from exc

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
        values: dict[str, Any] = {"updated_at": func.now()}
        if clear_repo:
            values["repo_id"] = None
        elif repo_id is not None:
            values["repo_id"] = repo_id
        if clear_mode:
            values["mode"] = None
        elif mode is not None:
            values["mode"] = mode
        if stage is not None:
            values["stage"] = stage
        if clear_domain_tag:
            values["domain_tag"] = None
        elif domain_tag is not None:
            values["domain_tag"] = domain_tag
        if clear_label_tag:
            values["label_tag"] = None
        elif label_tag is not None:
            values["label_tag"] = label_tag
        if priority is not None:
            values["priority"] = priority
        if agent_profile_id is not None:
            values["agent_profile_id"] = agent_profile_id
        if enabled is not None:
            values["enabled"] = bool(enabled)
        try:
            async with self._open_session() as session, session.begin():
                rows = (
                    (
                        await session.execute(
                            update(AllocationRule)
                            .where(col(AllocationRule.id) == rule_id)
                            .values(**values)
                            .returning(AllocationRule)
                        )
                    )
                    .scalars()
                    .all()
                )
                if not rows:
                    raise KeyError(f"Allocation rule {rule_id} not found.")
                rec = _allocation_model_to_record(rows[0])
                await self._emit_notify(
                    session, "allocation_updated", {"rule_id": rec.id, "stage": rec.stage, "actor": actor[:120]}
                )
                return rec
        except IntegrityError as exc:
            raise KeyError("Referenced repository or agent profile not found.") from exc

    async def delete_allocation_rule(self, rule_id: int, *, actor: str = "system") -> bool:
        async with self._open_session() as session, session.begin():
            result = cast(
                CursorResult[Any],
                await session.execute(delete(AllocationRule).where(col(AllocationRule.id) == rule_id)),
            )
            if int(result.rowcount or 0) == 0:
                return False
            await self._emit_notify(
                session, "allocation_updated", {"rule_id": rule_id, "deleted": True, "actor": actor[:120]}
            )
            return True

    async def list_active_runtime_leases(self) -> list[RuntimeLeaseRecord]:
        stmt = select(RuntimeLease).where(col(RuntimeLease.expires_at) > func.now())
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_lease_model_to_record(r) for r in rows]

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
        # Fixed lock ordering prevents deadlocks across replicas; never nest inside delta_locks.
        lock_keys = [
            "runtime_leases:global",
            f"runtime_leases:provider:{provider_name}",
        ]
        if agent_profile_id is not None:
            lock_keys.append(f"runtime_leases:agent:{agent_profile_id}")
        async with self._open_session() as session, session.begin():
            for lk in lock_keys:
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                    {"lock_key": lk},
                )
            await session.execute(delete(RuntimeLease).where(col(RuntimeLease.expires_at) <= func.now()))
            existing = (
                (await session.execute(select(RuntimeLease).where(col(RuntimeLease.lease_id) == lease_id)))
                .scalars()
                .first()
            )
            if existing is not None:
                if existing.worker_id == worker_id:
                    await session.execute(
                        update(RuntimeLease)
                        .where(col(RuntimeLease.lease_id) == lease_id)
                        .values(
                            heartbeat_at=func.now(),
                            expires_at=func.now() + text("make_interval(secs => :ttl)"),
                        ),
                        {"ttl": float(ttl_seconds)},
                    )
                    return True
                return False
            if ceiling is not None:
                global_count = int((await session.execute(select(func.count()).select_from(RuntimeLease))).scalar_one())
                if global_count >= ceiling:
                    return False
            provider_count = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(RuntimeLease)
                        .where(col(RuntimeLease.provider_name) == provider_name)
                    )
                ).scalar_one()
            )
            if provider_count >= eff_provider_cap:
                return False
            if agent_profile_id is not None and eff_agent_cap is not None:
                agent_count = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(RuntimeLease)
                            .where(col(RuntimeLease.agent_profile_id) == agent_profile_id)
                        )
                    ).scalar_one()
                )
                if agent_count >= eff_agent_cap:
                    return False
            await session.execute(
                text(
                    "INSERT INTO runtime_leases "
                    "(lease_id, provider_name, agent_profile_id, ticket_id, worker_id, acquired_at, heartbeat_at, expires_at) "
                    "VALUES (:lid, :pname, :aid, :tid, :wid, now(), now(), now() + make_interval(secs => :ttl))"
                ),
                {
                    "lid": lease_id,
                    "pname": provider_name,
                    "aid": agent_profile_id,
                    "tid": ticket_id,
                    "wid": worker_id,
                    "ttl": float(ttl_seconds),
                },
            )
            await self._emit_notify(
                session,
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
        async with self._open_session() as session, session.begin():
            res = cast(
                CursorResult[Any],
                await session.execute(
                    text(
                        "UPDATE runtime_leases "
                        "SET heartbeat_at = now(), expires_at = now() + make_interval(secs => :ttl) "
                        "WHERE lease_id = :lid AND worker_id = :wid AND expires_at > now()"
                    ),
                    {"lid": lease_id, "wid": worker_id, "ttl": float(ttl_seconds)},
                ),
            )
            return int(res.rowcount or 0) > 0

    async def release_runtime_lease(self, lease_id: str, *, worker_id: str | None = None) -> bool:
        async with self._open_session() as session, session.begin():
            stmt = delete(RuntimeLease).where(col(RuntimeLease.lease_id) == lease_id)
            if worker_id is not None:
                stmt = stmt.where(col(RuntimeLease.worker_id) == worker_id)
            rows = (
                await session.execute(
                    stmt.returning(col(RuntimeLease.provider_name), col(RuntimeLease.agent_profile_id))
                )
            ).all()
            if not rows:
                return False
            pname, aid = rows[0]
            await self._emit_notify(
                session,
                "lease_changed",
                {
                    "provider": str(pname),
                    "agent_profile_id": int(aid) if aid is not None else None,
                    "action": "released",
                },
            )
            return True
