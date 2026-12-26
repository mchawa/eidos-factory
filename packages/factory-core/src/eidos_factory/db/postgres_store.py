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
from sqlalchemy import and_, case, func, not_, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlmodel import col

from eidos_factory.db.migrate import normalize_psycopg_url
from eidos_factory.db.models import (
    AuditEvent,
    CircuitBreakerState,
    DeltaLock,
    Repo,
    SpecAllocation,
    StagedArtifact,
    Ticket,
    WaveBatch,
    WorkerRun,
)
from eidos_factory.db.types import (
    _MAX_BIGINT,
    ALL_TICKET_STATES,
    DEFAULT_BREAKER_KEY,
    FACTORY_EVENTS_CHANNEL,
    RETRYABLE_TICKET_STATES,
    WRITE_LOCK_OPERATIONS,
    AuditEventRecord,
    BreakerState,
    CircuitBreakerRecord,
    DeltaLockRecord,
    ForgeKind,
    LockAcquireResult,
    LockRequest,
    LockState,
    RepoRecord,
    SpecPrefix,
    TicketMode,
    TicketRecord,
    TicketState,
    WaveBatchRecord,
    WaveBatchState,
    WorkerRunRecord,
    _audit_model_to_record,
    _circuit_breaker_model_to_record,
    _deduplicate_lock_requests,
    _escape_ilike,
    _lock_model_to_record,
    _repo_model_to_record,
    _ticket_model_to_record,
    _utc_now,
    _validate_breaker_args,
    _validate_spec_seq_args,
    _wave_batch_model_to_record,
    _worker_run_model_to_record,
    encode_factory_event,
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
