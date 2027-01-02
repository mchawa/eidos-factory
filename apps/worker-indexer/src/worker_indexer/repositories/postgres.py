"""PostgreSQL 18 WorkerIndexerRepository built on worker_indexer.db.models + factory_core.db.engine."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import Interval, and_, case, delete, desc, exists, func, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import aliased
from sqlmodel import col

from factory_core.db.engine import (
    create_session_factory,
    discovery_source_to_record,
    enqueue_index_job_in_session,
    forge_credential_to_record,
    job_to_record,
    poll_state_to_record,
    repo_to_record,
    settings_to_record,
    snapshot_to_record,
)
from factory_core.db.types import (
    POLLER_LEADER_LOCK_KEY,
    DiscoverySourceRecord,
    ForgeCredentialRecord,
    ForgeKind,
    IndexJobRecord,
    QueueStats,
    RepoRecord,
    ServerSettingsRecord,
    SnapshotCreate,
    SnapshotRecord,
    TriggerSource,
    ensure_utc,
    normalize_repo_slug,
    truncate_error_message,
    validate_forge,
)
from worker_indexer.db.models import (
    API_TOKENS_TABLE,
    AUDIT_EVENTS_TABLE,
    DISCOVERY_SOURCES_TABLE,
    FORGE_CREDENTIALS_TABLE,
    REPOS_TABLE,
    SERVER_SETTINGS_TABLE,
    IndexJob,
    RepoPollState,
    Snapshot,
)
from worker_indexer.repositories.protocol import DiscoveredRepoUpsertResult, QueueHealthMetrics

_MAX_CLAIM_SCAN_ITERATIONS = 32
_REPO_PRUNE_LOCK_OFFSET = -1_000_000_000
_CORE_TABLES_HEALTH_SQL = text(
    "SELECT ("
    "to_regclass('snapshots') IS NOT NULL "
    "AND to_regclass('index_jobs') IS NOT NULL "
    "AND to_regclass('repo_poll_state') IS NOT NULL "
    "AND to_regclass('repos') IS NOT NULL"
    ")"
)


def _repo_prune_lock_key(repo_id: int) -> int:
    """Return a negative 64-bit advisory lock key distinct from positive repo_id and POLLER_LEADER_LOCK_KEY."""
    return _REPO_PRUNE_LOCK_OFFSET - int(repo_id)


_REPO_WITH_POLL_COLS = (
    REPOS_TABLE.c.id,
    REPOS_TABLE.c.forge,
    REPOS_TABLE.c.slug,
    REPOS_TABLE.c.default_branch,
    REPOS_TABLE.c.tracked_branches,
    REPOS_TABLE.c.clone_url,
    REPOS_TABLE.c.token_env,
    REPOS_TABLE.c.webhook_secret_env,
    REPOS_TABLE.c.enabled,
    REPOS_TABLE.c.index_enabled,
    REPOS_TABLE.c.portal_enabled,
    REPOS_TABLE.c.history_depth,
    REPOS_TABLE.c.max_snapshots,
    REPOS_TABLE.c.poll_interval_seconds,
    REPOS_TABLE.c.discovery_source_id,
    REPOS_TABLE.c.credential_profile_id,
    REPOS_TABLE.c.created_at,
    REPOS_TABLE.c.updated_at,
    REPOS_TABLE.c.github_app_id,
    REPOS_TABLE.c.github_app_installation_id,
    REPOS_TABLE.c.github_app_private_key_env,
    REPOS_TABLE.c.github_app_private_key_file,
    col(RepoPollState.last_polled_at).label("last_polled_at"),
    col(RepoPollState.last_remote_sha).label("last_remote_sha"),
    col(RepoPollState.branch_heads).label("branch_heads"),
    func.coalesce(col(RepoPollState.poll_failure_count), 0).label("poll_failure_count"),
    col(RepoPollState.next_poll_at).label("next_poll_at"),
)


class _SkipCandidateError(Exception):
    """Internal control-flow signal to roll back a savepoint when a candidate repo lock is contended."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class PostgresWorkerIndexerRepository:
    """Async Psycopg v3 / SQLModel repository owning worker-indexer job queue, snapshot, and poll-state queries."""

    def __init__(
        self,
        engine: AsyncEngine | None = None,
        *,
        session_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> None:
        if engine is None and session_factory is None:
            raise ValueError("Provide either engine or session_factory.")
        self._engine = engine
        self._session_factory = (
            session_factory if session_factory is not None else create_session_factory(cast(AsyncEngine, engine))
        )

    def _open_session(self) -> AbstractAsyncContextManager[Any]:
        return self._session_factory()

    async def check_health(self, *, timeout_seconds: float = 2.0) -> bool:
        async def _probe() -> bool:
            if self._engine is not None:
                async with self._engine.connect() as conn:
                    res = await conn.execute(_CORE_TABLES_HEALTH_SQL)
                    return bool(res.scalar())
            async with self._open_session() as session:
                res = await session.execute(_CORE_TABLES_HEALTH_SQL)
                return bool(res.scalar())

        try:
            return await asyncio.wait_for(_probe(), timeout=max(0.05, timeout_seconds))
        except (SQLAlchemyError, OSError, TimeoutError):
            return False

    # --- Settings & Repositories (read-only on api-index tables; writes strictly to repo_poll_state) ---

    async def get_server_settings(self) -> ServerSettingsRecord | None:
        stmt = select(SERVER_SETTINGS_TABLE).where(SERVER_SETTINGS_TABLE.c.id == 1)
        async with self._open_session() as session:
            row = (await session.execute(stmt)).mappings().one_or_none()
            return settings_to_record(row) if row is not None else None

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        stmt = (
            select(*_REPO_WITH_POLL_COLS)
            .select_from(REPOS_TABLE.outerjoin(RepoPollState, col(RepoPollState.repo_id) == REPOS_TABLE.c.id))
            .where(REPOS_TABLE.c.id == repo_id)
        )
        async with self._open_session() as session:
            row = (await session.execute(stmt)).mappings().one_or_none()
            return repo_to_record(row) if row is not None else None

    async def list_repos_due_for_poll(self, *, now: datetime | None = None, limit: int = 100) -> list[RepoRecord]:
        cutoff = ensure_utc(now) or _utc_now()
        default_poll_interval_subq = (
            select(SERVER_SETTINGS_TABLE.c.default_poll_interval_seconds)
            .where(SERVER_SETTINGS_TABLE.c.id == 1)
            .scalar_subquery()
        )
        effective_poll_interval = func.coalesce(
            REPOS_TABLE.c.poll_interval_seconds,
            default_poll_interval_subq,
            300,
        )
        stmt = (
            select(*_REPO_WITH_POLL_COLS)
            .select_from(REPOS_TABLE.outerjoin(RepoPollState, col(RepoPollState.repo_id) == REPOS_TABLE.c.id))
            .where(
                REPOS_TABLE.c.enabled.is_(True),
                REPOS_TABLE.c.index_enabled.is_(True),
                effective_poll_interval > 0,
                or_(col(RepoPollState.next_poll_at).is_(None), col(RepoPollState.next_poll_at) <= cutoff),
            )
            .order_by(col(RepoPollState.next_poll_at).asc().nulls_first(), REPOS_TABLE.c.id.asc())
            .limit(limit)
        )
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).mappings().all()
            return [repo_to_record(r) for r in rows]

    async def record_repo_poll_result(
        self,
        repo_id: int,
        *,
        next_poll_at: datetime,
        last_remote_sha: str | None = None,
        clear_last_remote_sha: bool = False,
        branch_heads: dict[str, str] | None = None,
        failed: bool = False,
        polled_at: datetime | None = None,
    ) -> RepoRecord:
        """Atomically upsert worker-owned repo_poll_state without ever writing to api-index's repos table."""
        when = ensure_utc(polled_at) or _utc_now()
        next_at = ensure_utc(next_poll_at) or when
        heads_payload = dict(branch_heads) if branch_heads is not None else None
        insert_last_sha = None if clear_last_remote_sha else last_remote_sha
        async with self._open_session() as session, session.begin():
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": repo_id})
            repo_row = (
                (await session.execute(select(REPOS_TABLE).where(REPOS_TABLE.c.id == repo_id))).mappings().one_or_none()
            )
            if repo_row is None:
                raise KeyError(f"Repository {repo_id} not found.")

            stmt = pg_insert(RepoPollState).values(
                repo_id=repo_id,
                last_polled_at=when,
                last_remote_sha=insert_last_sha,
                branch_heads=heads_payload if heads_payload is not None else {},
                poll_failure_count=1 if failed else 0,
                next_poll_at=next_at,
                updated_at=when,
            )
            last_sha_update: Any = (
                None
                if clear_last_remote_sha
                else (
                    stmt.excluded.last_remote_sha if last_remote_sha is not None else col(RepoPollState.last_remote_sha)
                )
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[col(RepoPollState.repo_id)],
                set_={
                    "last_polled_at": stmt.excluded.last_polled_at,
                    "last_remote_sha": last_sha_update,
                    "branch_heads": (
                        stmt.excluded.branch_heads if heads_payload is not None else col(RepoPollState.branch_heads)
                    ),
                    "poll_failure_count": (col(RepoPollState.poll_failure_count) + 1) if failed else 0,
                    "next_poll_at": stmt.excluded.next_poll_at,
                    "updated_at": stmt.excluded.updated_at,
                },
            ).returning(RepoPollState)
            poll_row = (await session.execute(stmt)).scalar_one()
            return repo_to_record(repo_row, poll_state=poll_state_to_record(poll_row))

    # --- Snapshots ---

    async def _upsert_snapshot_in_tx(
        self,
        session: Any,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool,
    ) -> SnapshotRecord:
        if (
            snapshot.uncompressed_bytes < 0
            or snapshot.zstd_bytes < 0
            or snapshot.gzip_bytes < 0
            or snapshot.build_duration_ms < 0
        ):
            raise ValueError("Snapshot byte counts and build_duration_ms must be non-negative.")

        built_at = ensure_utc(snapshot.built_at) or _utc_now()
        if update_latest:
            await session.execute(
                update(Snapshot)
                .where(
                    col(Snapshot.repo_id) == snapshot.repo_id,
                    col(Snapshot.branch) == snapshot.branch,
                    col(Snapshot.is_latest).is_(True),
                )
                .values(is_latest=False)
            )

        stmt = pg_insert(Snapshot).values(
            repo_id=snapshot.repo_id,
            commit_sha=snapshot.commit_sha,
            branch=snapshot.branch,
            schema_version=snapshot.schema_version,
            embedding_schema_version=snapshot.embedding_schema_version,
            uncompressed_sha256=snapshot.uncompressed_sha256,
            uncompressed_bytes=snapshot.uncompressed_bytes,
            zstd_object_key=snapshot.zstd_object_key,
            zstd_sha256=snapshot.zstd_sha256,
            zstd_bytes=snapshot.zstd_bytes,
            gzip_object_key=snapshot.gzip_object_key,
            gzip_sha256=snapshot.gzip_sha256,
            gzip_bytes=snapshot.gzip_bytes,
            has_embeddings=snapshot.has_embeddings,
            embedding_warning=snapshot.embedding_warning,
            portal_prefix=snapshot.portal_prefix,
            portal_built_at=ensure_utc(snapshot.portal_built_at),
            portal_warning=snapshot.portal_warning,
            is_latest=update_latest,
            built_at=built_at,
            build_duration_ms=snapshot.build_duration_ms,
        )
        set_cols: dict[str, Any] = {
            "uncompressed_sha256": stmt.excluded.uncompressed_sha256,
            "uncompressed_bytes": stmt.excluded.uncompressed_bytes,
            "zstd_object_key": stmt.excluded.zstd_object_key,
            "zstd_sha256": stmt.excluded.zstd_sha256,
            "zstd_bytes": stmt.excluded.zstd_bytes,
            "gzip_object_key": stmt.excluded.gzip_object_key,
            "gzip_sha256": stmt.excluded.gzip_sha256,
            "gzip_bytes": stmt.excluded.gzip_bytes,
            "has_embeddings": stmt.excluded.has_embeddings,
            "embedding_warning": stmt.excluded.embedding_warning,
            "portal_prefix": stmt.excluded.portal_prefix,
            "portal_built_at": stmt.excluded.portal_built_at,
            "portal_warning": stmt.excluded.portal_warning,
            "built_at": stmt.excluded.built_at,
            "build_duration_ms": stmt.excluded.build_duration_ms,
        }
        if update_latest:
            set_cols["is_latest"] = True
        stmt = stmt.on_conflict_do_update(
            constraint="snapshots_repo_branch_commit_schema_key",
            set_=set_cols,
        ).returning(Snapshot)
        row = (await session.execute(stmt)).scalar_one()
        return snapshot_to_record(row)

    async def get_latest_snapshot(self, repo_id: int, *, branch: str | None = None) -> SnapshotRecord | None:
        clean_branch = branch.strip() if isinstance(branch, str) else ""
        if clean_branch:
            stmt = select(Snapshot).where(
                col(Snapshot.repo_id) == repo_id,
                col(Snapshot.branch) == clean_branch,
                col(Snapshot.is_latest).is_(True),
            )
        else:
            stmt = (
                select(Snapshot)
                .join(REPOS_TABLE, REPOS_TABLE.c.id == col(Snapshot.repo_id))
                .where(
                    col(Snapshot.repo_id) == repo_id,
                    col(Snapshot.branch) == REPOS_TABLE.c.default_branch,
                    col(Snapshot.is_latest).is_(True),
                )
            )
        async with self._open_session() as session:
            row = (await session.execute(stmt)).scalar_one_or_none()
            return snapshot_to_record(row) if row is not None else None

    async def get_branch_latest_snapshots_for_repo(self, repo_id: int) -> dict[str, SnapshotRecord]:
        stmt = (
            select(Snapshot)
            .where(col(Snapshot.repo_id) == repo_id, col(Snapshot.is_latest).is_(True))
            .order_by(col(Snapshot.branch).asc())
        )
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return {snap.branch: snapshot_to_record(snap) for snap in rows}

    async def commit_snapshot(
        self,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool = True,
    ) -> SnapshotRecord:
        async with self._open_session() as session, session.begin():
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": snapshot.repo_id})
            repo_exists = (
                await session.execute(select(REPOS_TABLE.c.id).where(REPOS_TABLE.c.id == snapshot.repo_id))
            ).scalar_one_or_none()
            if repo_exists is None:
                raise KeyError(f"Repository {snapshot.repo_id} not found.")
            return await self._upsert_snapshot_in_tx(session, snapshot, update_latest=update_latest)

    async def list_all_snapshot_object_keys(self) -> set[str]:
        async with self._open_session() as session:
            rows = (await session.execute(select(col(Snapshot.zstd_object_key), col(Snapshot.gzip_object_key)))).all()
            keys: set[str] = set()
            for zstd_key, gzip_key in rows:
                if zstd_key:
                    keys.add(zstd_key)
                if gzip_key:
                    keys.add(gzip_key)
            return keys

    async def list_all_portal_prefixes(self) -> set[str]:
        async with self._open_session() as session:
            rows = (
                (
                    await session.execute(
                        select(col(Snapshot.portal_prefix)).where(col(Snapshot.portal_prefix).is_not(None))
                    )
                )
                .scalars()
                .all()
            )
            return {str(prefix).strip().rstrip("/") for prefix in rows if prefix and str(prefix).strip()}

    async def prune_old_snapshots(
        self,
        repo_id: int,
        *,
        max_snapshots: int,
        branch: str | None = None,
    ) -> list[str]:
        if max_snapshots < 1:
            raise ValueError("max_snapshots must be >= 1.")
        target_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        async with self._open_session() as session, session.begin():
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": repo_id})
            rows = (
                (
                    await session.execute(
                        select(Snapshot)
                        .where(col(Snapshot.repo_id) == repo_id)
                        .order_by(desc(col(Snapshot.is_latest)), desc(col(Snapshot.built_at)), desc(col(Snapshot.id)))
                    )
                )
                .scalars()
                .all()
            )
            by_branch: dict[str, list[Snapshot]] = {}
            for snap in rows:
                by_branch.setdefault(snap.branch, []).append(snap)

            keep: list[Snapshot] = []
            prune: list[Snapshot] = []
            for br_name, br_rows in by_branch.items():
                if target_branch is None or br_name == target_branch:
                    keep.extend(br_rows[:max_snapshots])
                    prune.extend(br_rows[max_snapshots:])
                else:
                    keep.extend(br_rows)

            if not prune:
                return []
            keep_keys = {k for s in keep for k in (s.zstd_object_key, s.gzip_object_key)}
            keep_portals = {
                s.portal_prefix.strip().rstrip("/") for s in keep if s.portal_prefix and s.portal_prefix.strip()
            }
            prune_ids = [s.id for s in prune if s.id is not None]
            await session.execute(delete(Snapshot).where(col(Snapshot.id).in_(prune_ids)))

            # Defer immediate S3 object deletion to OrphanGarbageCollector if another worker already started
            # a running job for repo_id (which may concurrently upload/reference the same commit-SHA object key).
            has_running = (
                await session.execute(
                    select(col(IndexJob.id))
                    .where(col(IndexJob.repo_id) == repo_id, col(IndexJob.status) == "running")
                    .limit(1)
                )
            ).scalar_one_or_none()
            if has_running is not None:
                return []

            pruned_keys: set[str] = set()
            for snap in prune:
                for key in (snap.zstd_object_key, snap.gzip_object_key):
                    if key not in keep_keys:
                        pruned_keys.add(key)
                if snap.portal_prefix and snap.portal_prefix.strip():
                    norm_prefix = snap.portal_prefix.strip().rstrip("/")
                    if norm_prefix and norm_prefix not in keep_portals:
                        pruned_keys.add(f"{norm_prefix}/")
            return sorted(pruned_keys)

    async def prune_branch_snapshots(
        self,
        repo_id: int,
        *,
        branches: Sequence[str],
    ) -> list[str]:
        target_branches = sorted({b.strip() for b in branches if isinstance(b, str) and b.strip()})
        if not target_branches:
            return []
        async with self._open_session() as session, session.begin():
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": repo_id})
            active_rows = (
                await session.execute(
                    select(col(IndexJob.branch), col(IndexJob.status)).where(
                        col(IndexJob.repo_id) == repo_id,
                        col(IndexJob.status).in_(("queued", "running")),
                    )
                )
            ).all()
            active_branches = {str(br) for br, _st in active_rows}
            has_running = any(str(st) == "running" for _br, st in active_rows)
            prunable_set = {b for b in target_branches if b not in active_branches}
            if not prunable_set:
                return []

            rows = (await session.execute(select(Snapshot).where(col(Snapshot.repo_id) == repo_id))).scalars().all()
            prune = [s for s in rows if s.branch in prunable_set]
            if not prune:
                return []
            keep = [s for s in rows if s.branch not in prunable_set]
            keep_keys = {k for s in keep for k in (s.zstd_object_key, s.gzip_object_key)}
            keep_portals = {
                s.portal_prefix.strip().rstrip("/") for s in keep if s.portal_prefix and s.portal_prefix.strip()
            }
            prune_ids = [s.id for s in prune if s.id is not None]
            await session.execute(delete(Snapshot).where(col(Snapshot.id).in_(prune_ids)))
            if has_running:
                return []
            pruned_keys: set[str] = set()
            for snap in prune:
                for key in (snap.zstd_object_key, snap.gzip_object_key):
                    if key not in keep_keys:
                        pruned_keys.add(key)
                if snap.portal_prefix and snap.portal_prefix.strip():
                    norm_prefix = snap.portal_prefix.strip().rstrip("/")
                    if norm_prefix and norm_prefix not in keep_portals:
                        pruned_keys.add(f"{norm_prefix}/")
            return sorted(pruned_keys)

    # --- Index Job Queue ---

    async def enqueue_job(
        self,
        repo_id: int,
        *,
        requested_sha: str | None = None,
        branch: str | None = None,
        trigger_source: TriggerSource = "poll",
        priority: int = 100,
        max_attempts: int = 3,
        run_after: datetime | None = None,
    ) -> IndexJobRecord:
        async with self._open_session() as session, session.begin():
            return await enqueue_index_job_in_session(
                session,
                repo_id=repo_id,
                requested_sha=requested_sha,
                branch=branch,
                trigger_source=trigger_source,
                priority=priority,
                max_attempts=max_attempts,
                run_after=run_after,
            )

    async def claim_next_job(self, worker_id: str, *, lease_seconds: int = 300) -> IndexJobRecord | None:
        """Claim the highest-priority ready queued job without scanning advisory locks across unsorted rows.

        Selects a single ``LIMIT 1`` candidate with ``NOT EXISTS (... status = 'running') FOR UPDATE SKIP LOCKED``,
        then acquires ``pg_try_advisory_xact_lock(repo_id)`` on ONLY that candidate's ``repo_id`` inside a savepoint
        retry loop and transitions it atomically to ``running``.
        """
        clean_worker = worker_id.strip()
        if not clean_worker:
            raise ValueError("worker_id must not be empty.")
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be >= 1.")

        running_alias = aliased(IndexJob, name="running_jobs")
        skipped_repo_ids: list[int] = []

        async with self._open_session() as session, session.begin():
            for _ in range(_MAX_CLAIM_SCAN_ITERATIONS):
                try:
                    async with session.begin_nested():
                        no_running_subq = ~exists(
                            select(1).where(
                                col(running_alias.repo_id) == col(IndexJob.repo_id),
                                col(running_alias.status) == "running",
                            )
                        )
                        cand_stmt = (
                            select(col(IndexJob.id), col(IndexJob.repo_id))
                            .where(
                                col(IndexJob.status) == "queued",
                                col(IndexJob.run_after) <= func.now(),
                                no_running_subq,
                            )
                            .order_by(col(IndexJob.priority).asc(), col(IndexJob.id).asc())
                            .with_for_update(skip_locked=True)
                            .limit(1)
                        )
                        if skipped_repo_ids:
                            cand_stmt = cand_stmt.where(col(IndexJob.repo_id).notin_(skipped_repo_ids))

                        cand = (await session.execute(cand_stmt)).one_or_none()
                        if cand is None:
                            return None
                        job_id, repo_id = int(cand[0]), int(cand[1])

                        locked = bool(
                            (
                                await session.execute(
                                    text(
                                        "SELECT CASE WHEN pg_try_advisory_xact_lock(:prune_lock_key) "
                                        "THEN pg_try_advisory_xact_lock(:repo_id) ELSE false END"
                                    ),
                                    {"prune_lock_key": _repo_prune_lock_key(repo_id), "repo_id": repo_id},
                                )
                            ).scalar()
                        )
                        if not locked:
                            skipped_repo_ids.append(repo_id)
                            raise _SkipCandidateError

                        lease_interval = literal(timedelta(seconds=lease_seconds), type_=Interval())
                        upd_stmt = (
                            update(IndexJob)
                            .where(
                                col(IndexJob.id) == job_id,
                                col(IndexJob.status) == "queued",
                                ~exists(
                                    select(1).where(
                                        col(running_alias.repo_id) == repo_id,
                                        col(running_alias.status) == "running",
                                    )
                                ),
                            )
                            .values(
                                status="running",
                                attempts=col(IndexJob.attempts) + 1,
                                worker_id=clean_worker,
                                lease_expires_at=func.now() + lease_interval,
                                started_at=func.now(),
                                updated_at=func.now(),
                            )
                            .returning(IndexJob)
                        )
                        claimed = (await session.execute(upd_stmt)).scalar_one_or_none()
                        if claimed is None:
                            skipped_repo_ids.append(repo_id)
                            raise _SkipCandidateError
                        return job_to_record(claimed)
                except _SkipCandidateError:
                    continue
        return None

    async def heartbeat_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        *,
        lease_seconds: int = 300,
    ) -> bool:
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be >= 1.")
        lease_interval = literal(timedelta(seconds=lease_seconds), type_=Interval())
        async with self._open_session() as session, session.begin():
            res = cast(
                CursorResult[Any],
                await session.execute(
                    update(IndexJob)
                    .where(
                        col(IndexJob.id) == job_id,
                        col(IndexJob.status) == "running",
                        col(IndexJob.worker_id) == worker_id,
                        col(IndexJob.attempts) == attempts,
                    )
                    .values(lease_expires_at=func.now() + lease_interval, updated_at=func.now())
                ),
            )
            return (res.rowcount or 0) == 1

    async def commit_snapshot_and_complete_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool = True,
    ) -> SnapshotRecord | None:
        async with self._open_session() as session, session.begin():
            job_repo_id = (
                await session.execute(select(col(IndexJob.repo_id)).where(col(IndexJob.id) == job_id))
            ).scalar_one_or_none()
            if job_repo_id is None:
                return None
            if snapshot.repo_id != int(job_repo_id):
                raise ValueError(f"Snapshot repo_id {snapshot.repo_id} does not match job repo_id {job_repo_id}.")
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": int(job_repo_id)})

            fenced_job = (
                await session.execute(
                    select(IndexJob)
                    .where(
                        col(IndexJob.id) == job_id,
                        col(IndexJob.status) == "running",
                        col(IndexJob.worker_id) == worker_id,
                        col(IndexJob.attempts) == attempts,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if fenced_job is None:
                return None
            if snapshot.branch != fenced_job.branch:
                raise ValueError(
                    f"Snapshot branch {snapshot.branch!r} does not match job branch {fenced_job.branch!r}."
                )

            repo_exists = (
                await session.execute(select(REPOS_TABLE.c.id).where(REPOS_TABLE.c.id == int(job_repo_id)))
            ).scalar_one_or_none()
            now = _utc_now()
            if repo_exists is None:
                fenced_job.status = "cancelled"
                fenced_job.error_message = "Repository deleted before snapshot commit"
                fenced_job.finished_at = now
                fenced_job.lease_expires_at = None
                fenced_job.updated_at = now
                await session.flush()
                return None

            snap = await self._upsert_snapshot_in_tx(session, snapshot, update_latest=update_latest)
            fenced_job.status = "succeeded"
            fenced_job.snapshot_id = snap.id
            fenced_job.finished_at = now
            fenced_job.lease_expires_at = None
            fenced_job.error_message = None
            fenced_job.updated_at = now
            await session.flush()
            return snap

    async def fail_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        error_message: str,
        *,
        retry_delay_seconds: int = 30,
    ) -> bool:
        err = truncate_error_message(error_message)
        delay = max(0, retry_delay_seconds)
        async with self._open_session() as session, session.begin():
            job_repo_id = (
                await session.execute(select(col(IndexJob.repo_id)).where(col(IndexJob.id) == job_id))
            ).scalar_one_or_none()
            if job_repo_id is None:
                return False
            repo_id = int(job_repo_id)
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": repo_id})

            job = (
                await session.execute(
                    select(IndexJob)
                    .where(
                        col(IndexJob.id) == job_id,
                        col(IndexJob.status) == "running",
                        col(IndexJob.worker_id) == worker_id,
                        col(IndexJob.attempts) == attempts,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if job is None:
                return False

            now = _utc_now()
            if job.attempts >= job.max_attempts:
                job.status = "failed"
                job.error_message = err
                job.finished_at = now
                job.lease_expires_at = None
                job.updated_at = now
                await session.flush()
                return True

            has_queued = (
                await session.execute(
                    select(col(IndexJob.id))
                    .where(
                        col(IndexJob.repo_id) == repo_id,
                        col(IndexJob.branch) == job.branch,
                        col(IndexJob.status) == "queued",
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if has_queued is not None:
                job.status = "cancelled"
                job.error_message = truncate_error_message(f"Superseded by newer queued job: {err}")
                job.finished_at = now
                job.lease_expires_at = None
                job.updated_at = now
                await session.flush()
                return True

            delay_interval = literal(timedelta(seconds=delay), type_=Interval())
            await session.execute(
                update(IndexJob)
                .where(col(IndexJob.id) == job_id)
                .values(
                    status="queued",
                    error_message=err,
                    worker_id=None,
                    lease_expires_at=None,
                    run_after=func.now() + delay_interval,
                    updated_at=func.now(),
                )
            )
            return True

    async def cancel_running_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        reason: str,
    ) -> bool:
        err = truncate_error_message(reason)
        async with self._open_session() as session, session.begin():
            job_repo_id = (
                await session.execute(select(col(IndexJob.repo_id)).where(col(IndexJob.id) == job_id))
            ).scalar_one_or_none()
            if job_repo_id is None:
                return False
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": int(job_repo_id)})

            job = (
                await session.execute(
                    select(IndexJob)
                    .where(
                        col(IndexJob.id) == job_id,
                        col(IndexJob.status) == "running",
                        col(IndexJob.worker_id) == worker_id,
                        col(IndexJob.attempts) == attempts,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if job is None:
                return False

            now = _utc_now()
            job.status = "cancelled"
            job.error_message = err
            job.finished_at = now
            job.lease_expires_at = None
            job.updated_at = now
            await session.flush()
            return True

    async def release_job_lease(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        *,
        reason: str = "Worker shutting down; lease released",
    ) -> bool:
        err = truncate_error_message(reason)
        async with self._open_session() as session, session.begin():
            job_repo_id = (
                await session.execute(select(col(IndexJob.repo_id)).where(col(IndexJob.id) == job_id))
            ).scalar_one_or_none()
            if job_repo_id is None:
                return False
            repo_id = int(job_repo_id)
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": repo_id})

            job = (
                await session.execute(
                    select(IndexJob)
                    .where(
                        col(IndexJob.id) == job_id,
                        col(IndexJob.status) == "running",
                        col(IndexJob.worker_id) == worker_id,
                        col(IndexJob.attempts) == attempts,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if job is None:
                return False

            has_queued = (
                await session.execute(
                    select(col(IndexJob.id))
                    .where(
                        col(IndexJob.repo_id) == repo_id,
                        col(IndexJob.branch) == job.branch,
                        col(IndexJob.status) == "queued",
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            now = _utc_now()
            if has_queued is not None:
                job.status = "cancelled"
                job.error_message = truncate_error_message(f"Superseded by newer queued job: {err}")
                job.finished_at = now
                job.lease_expires_at = None
                job.updated_at = now
                await session.flush()
                return True

            await session.execute(
                update(IndexJob)
                .where(col(IndexJob.id) == job_id)
                .values(
                    status="queued",
                    attempts=func.greatest(col(IndexJob.attempts) - 1, 0),
                    error_message=err,
                    worker_id=None,
                    lease_expires_at=None,
                    run_after=func.now(),
                    updated_at=func.now(),
                )
            )
            return True

    async def reclaim_expired_jobs(
        self,
        *,
        base_backoff_seconds: int = 30,
        max_backoff_seconds: int = 3600,
    ) -> int:
        async with self._open_session() as session:
            expired_rows = (
                await session.execute(
                    select(col(IndexJob.id), col(IndexJob.repo_id))
                    .where(
                        col(IndexJob.status) == "running",
                        col(IndexJob.lease_expires_at).is_not(None),
                        col(IndexJob.lease_expires_at) <= func.now(),
                    )
                    .order_by(col(IndexJob.id).asc())
                )
            ).all()

        reclaimed = 0
        for row_job_id, row_repo_id in expired_rows:
            job_id = int(row_job_id)
            repo_id = int(row_repo_id)
            async with self._open_session() as session, session.begin():
                locked = bool(
                    (
                        await session.execute(
                            text("SELECT pg_try_advisory_xact_lock(:repo_id)"),
                            {"repo_id": repo_id},
                        )
                    ).scalar()
                )
                if not locked:
                    continue
                check_now = _utc_now()
                job = (
                    await session.execute(
                        select(IndexJob)
                        .where(
                            col(IndexJob.id) == job_id,
                            col(IndexJob.status) == "running",
                            col(IndexJob.lease_expires_at).is_not(None),
                            col(IndexJob.lease_expires_at) <= func.now(),
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if job is None:
                    continue
                if job.attempts >= job.max_attempts:
                    job.status = "failed"
                    job.error_message = f"Worker lease expired after {job.attempts}/{job.max_attempts} attempts"
                    job.finished_at = check_now
                    job.lease_expires_at = None
                    job.updated_at = check_now
                    await session.flush()
                else:
                    has_queued = (
                        await session.execute(
                            select(col(IndexJob.id))
                            .where(
                                col(IndexJob.repo_id) == repo_id,
                                col(IndexJob.branch) == job.branch,
                                col(IndexJob.status) == "queued",
                            )
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if has_queued is not None:
                        job.status = "cancelled"
                        job.error_message = "Worker lease expired; superseded by newer queued job"
                        job.finished_at = check_now
                        job.lease_expires_at = None
                        job.updated_at = check_now
                        await session.flush()
                    else:
                        delay = min(
                            max_backoff_seconds,
                            max(0, base_backoff_seconds) * (2 ** max(0, job.attempts - 1)),
                        )
                        delay_interval = literal(timedelta(seconds=delay), type_=Interval())
                        await session.execute(
                            update(IndexJob)
                            .where(col(IndexJob.id) == job_id)
                            .values(
                                status="queued",
                                worker_id=None,
                                lease_expires_at=None,
                                run_after=func.now() + delay_interval,
                                error_message=(
                                    f"Worker lease expired (attempt {job.attempts}); requeued with {delay}s backoff"
                                ),
                                updated_at=func.now(),
                            )
                        )
                reclaimed += 1
        return reclaimed

    async def get_queue_stats(self) -> QueueStats:
        now = _utc_now()
        async with self._open_session() as session:
            repos_total = int((await session.execute(select(func.count(REPOS_TABLE.c.id)))).scalar_one() or 0)
            repos_enabled = int(
                (
                    await session.execute(select(func.count(REPOS_TABLE.c.id)).where(REPOS_TABLE.c.enabled.is_(True)))
                ).scalar_one()
                or 0
            )
            snapshots_total = int((await session.execute(select(func.count(col(Snapshot.id))))).scalar_one() or 0)
            active_tokens = int(
                (
                    await session.execute(
                        select(func.count(API_TOKENS_TABLE.c.id)).where(
                            API_TOKENS_TABLE.c.revoked_at.is_(None),
                            or_(API_TOKENS_TABLE.c.expires_at.is_(None), API_TOKENS_TABLE.c.expires_at > now),
                        )
                    )
                ).scalar_one()
                or 0
            )
            job_rows = (
                await session.execute(
                    select(col(IndexJob.status), func.count(col(IndexJob.id))).group_by(col(IndexJob.status))
                )
            ).all()
            counts = {"queued": 0, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0}
            for st, cnt in job_rows:
                counts[str(st)] = int(cnt)
        return QueueStats(
            repos_total=repos_total,
            repos_enabled=repos_enabled,
            snapshots_total=snapshots_total,
            active_tokens=active_tokens,
            jobs_queued=counts["queued"],
            jobs_running=counts["running"],
            jobs_succeeded=counts["succeeded"],
            jobs_failed=counts["failed"],
            jobs_cancelled=counts["cancelled"],
        )

    # --- Forge Credential Profiles (Read-Only) ---

    async def get_forge_credential(self, credential_id: int) -> ForgeCredentialRecord | None:
        stmt = select(FORGE_CREDENTIALS_TABLE).where(FORGE_CREDENTIALS_TABLE.c.id == credential_id)
        async with self._open_session() as session:
            row = (await session.execute(stmt)).mappings().one_or_none()
            return forge_credential_to_record(row) if row is not None else None

    async def get_forge_credentials_by_ids(self, credential_ids: Sequence[int]) -> dict[int, ForgeCredentialRecord]:
        unique_ids = sorted({int(cid) for cid in credential_ids})
        if not unique_ids:
            return {}
        stmt = select(FORGE_CREDENTIALS_TABLE).where(FORGE_CREDENTIALS_TABLE.c.id.in_(unique_ids))
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).mappings().all()
            return {int(r["id"]): forge_credential_to_record(r) for r in rows}

    async def get_queue_health_metrics(
        self,
        *,
        now: datetime | None = None,
        overdue_grace_seconds: int = 300,
        poller_enabled: bool = True,
    ) -> QueueHealthMetrics:
        cutoff = ensure_utc(now) or _utc_now()
        overdue_cutoff = cutoff - timedelta(seconds=max(0, int(overdue_grace_seconds)))

        queue_stmt = select(
            func.count(col(IndexJob.id)).label("jobs_queued"),
            func.min(case((col(IndexJob.run_after) <= cutoff, col(IndexJob.run_after)), else_=None)).label(
                "oldest_runnable_at"
            ),
        ).where(col(IndexJob.status) == "queued")

        default_poll_interval_subq = (
            select(SERVER_SETTINGS_TABLE.c.default_poll_interval_seconds)
            .where(SERVER_SETTINGS_TABLE.c.id == 1)
            .scalar_subquery()
        )
        effective_poll_interval = func.coalesce(
            REPOS_TABLE.c.poll_interval_seconds,
            default_poll_interval_subq,
            300,
        )
        polling_enabled_for_repo = effective_poll_interval > 0

        has_latest_snapshot = exists(
            select(literal(1)).where(
                col(Snapshot.repo_id) == REPOS_TABLE.c.id,
                col(Snapshot.is_latest).is_(True),
            )
        )
        has_active_job = exists(
            select(literal(1)).where(
                col(IndexJob.repo_id) == REPOS_TABLE.c.id,
                col(IndexJob.status).in_(("queued", "running")),
            )
        )
        poll_failed = and_(
            polling_enabled_for_repo,
            func.coalesce(col(RepoPollState.poll_failure_count), 0) > 0,
        )
        empty_branch_heads = func.coalesce(col(RepoPollState.branch_heads), literal({}, type_=JSONB())) == literal(
            {}, type_=JSONB()
        )
        no_matched_branches = and_(
            empty_branch_heads,
            col(RepoPollState.last_remote_sha).is_(None),
        )
        missing_snapshot = and_(
            col(RepoPollState.last_polled_at).is_not(None),
            ~has_latest_snapshot,
            ~has_active_job,
            ~and_(
                no_matched_branches,
                or_(
                    func.coalesce(col(RepoPollState.poll_failure_count), 0) == 0,
                    ~polling_enabled_for_repo,
                ),
            ),
        )
        stale_conditions = [poll_failed, missing_snapshot]
        if poller_enabled:
            stale_conditions.append(
                and_(
                    polling_enabled_for_repo,
                    col(RepoPollState.next_poll_at).is_not(None),
                    col(RepoPollState.next_poll_at) < overdue_cutoff,
                )
            )
        stale_stmt = (
            select(func.count(REPOS_TABLE.c.id))
            .select_from(REPOS_TABLE.outerjoin(RepoPollState, col(RepoPollState.repo_id) == REPOS_TABLE.c.id))
            .where(
                REPOS_TABLE.c.enabled.is_(True),
                REPOS_TABLE.c.index_enabled.is_(True),
                or_(*stale_conditions),
            )
        )

        async with self._open_session() as session:
            queue_row = (await session.execute(queue_stmt)).one()
            jobs_queued = int(queue_row[0] or 0)
            oldest_runnable_at = ensure_utc(queue_row[1]) if queue_row[1] is not None else None
            oldest_age = 0.0 if oldest_runnable_at is None else max(0.0, (cutoff - oldest_runnable_at).total_seconds())
            repos_stale = int((await session.execute(stale_stmt)).scalar_one() or 0)

        return QueueHealthMetrics(
            jobs_queued=jobs_queued,
            oldest_queued_job_age_seconds=oldest_age,
            repos_stale=repos_stale,
        )

    # --- Discovery Sources ---

    async def list_discovery_sources_due_for_sync(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[DiscoverySourceRecord]:
        cutoff = ensure_utc(now) or _utc_now()
        scheduled_due = and_(
            DISCOVERY_SOURCES_TABLE.c.enabled.is_(True),
            DISCOVERY_SOURCES_TABLE.c.sync_interval_seconds > 0,
            or_(
                DISCOVERY_SOURCES_TABLE.c.next_sync_at.is_(None),
                DISCOVERY_SOURCES_TABLE.c.next_sync_at <= cutoff,
            ),
        )
        stmt = (
            select(DISCOVERY_SOURCES_TABLE)
            .where(or_(DISCOVERY_SOURCES_TABLE.c.sync_requested_at.is_not(None), scheduled_due))
            .order_by(
                DISCOVERY_SOURCES_TABLE.c.sync_requested_at.asc().nulls_last(),
                DISCOVERY_SOURCES_TABLE.c.next_sync_at.asc().nulls_first(),
                DISCOVERY_SOURCES_TABLE.c.id.asc(),
            )
            .limit(limit)
        )
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).mappings().all()
            return [discovery_source_to_record(r) for r in rows]

    async def list_repos_for_discovery_source(self, source_id: int) -> list[RepoRecord]:
        stmt = (
            select(*_REPO_WITH_POLL_COLS)
            .select_from(REPOS_TABLE.outerjoin(RepoPollState, col(RepoPollState.repo_id) == REPOS_TABLE.c.id))
            .where(REPOS_TABLE.c.discovery_source_id == source_id)
            .order_by(REPOS_TABLE.c.id.asc())
        )
        async with self._open_session() as session:
            rows = (await session.execute(stmt)).mappings().all()
            return [repo_to_record(r) for r in rows]

    async def upsert_discovered_repo(
        self,
        *,
        source_id: int,
        forge: ForgeKind,
        slug: str,
        default_branch: str,
        clone_url: str,
        token_env: str | None,
        webhook_secret_env: str | None,
        default_index_enabled: bool,
        credential_profile_id: int | None = None,
    ) -> DiscoveredRepoUpsertResult:
        valid_forge = validate_forge(forge)
        norm_slug = normalize_repo_slug(slug)
        clean_branch = default_branch.strip() or "main"
        insert_token_env = None if credential_profile_id is not None else token_env
        now = _utc_now()
        async with self._open_session() as session, session.begin():
            insert_stmt = (
                pg_insert(REPOS_TABLE)
                .values(
                    forge=valid_forge,
                    slug=norm_slug,
                    default_branch=clean_branch,
                    tracked_branches=[clean_branch],
                    clone_url=clone_url,
                    token_env=insert_token_env,
                    credential_profile_id=credential_profile_id,
                    webhook_secret_env=webhook_secret_env,
                    enabled=True,
                    index_enabled=default_index_enabled,
                    discovery_source_id=source_id,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=[REPOS_TABLE.c.forge, REPOS_TABLE.c.slug])
                .returning(REPOS_TABLE)
            )
            inserted = (await session.execute(insert_stmt)).mappings().one_or_none()
            if inserted is not None:
                return DiscoveredRepoUpsertResult(repo=repo_to_record(inserted), outcome="registered")

            existing = (
                (
                    await session.execute(
                        select(REPOS_TABLE)
                        .where(REPOS_TABLE.c.forge == valid_forge, REPOS_TABLE.c.slug == norm_slug)
                        .with_for_update()
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing is None:
                raise KeyError(f"Repository '{valid_forge}:{norm_slug}' was deleted concurrently during upsert.")
            existing_rec = repo_to_record(existing)
            if existing_rec.discovery_source_id != source_id:
                return DiscoveredRepoUpsertResult(repo=existing_rec, outcome="skipped_manual")

            was_disabled = not existing_rec.enabled
            # Preserve explicit GitHub App / profile overrides on owned repos. Inline token_env is NOT treated
            # as a manual override here because discovered rows do not record previous source token_env, so doing
            # so would block migrating an existing PAT discovery source to a reusable credential_profile_id.
            has_manual_override = (
                existing_rec.github_app_id is not None or existing_rec.credential_profile_id is not None
            )
            if has_manual_override:
                effective_profile_id = existing_rec.credential_profile_id
                effective_token_env = existing_rec.token_env
            elif credential_profile_id is not None:
                effective_profile_id = credential_profile_id
                effective_token_env = None
            else:
                effective_profile_id = None
                effective_token_env = token_env

            default_branch_changed = existing_rec.default_branch != clean_branch
            new_tracked_branches = (
                [clean_branch]
                if default_branch_changed and existing_rec.tracked_branches == (existing_rec.default_branch,)
                else list(existing_rec.tracked_branches)
            )
            metadata_changed = (
                default_branch_changed
                or existing_rec.clone_url != clone_url
                or existing_rec.token_env != effective_token_env
                or existing_rec.credential_profile_id != effective_profile_id
                or existing_rec.webhook_secret_env != webhook_secret_env
            )
            if not was_disabled and not metadata_changed:
                return DiscoveredRepoUpsertResult(repo=existing_rec, outcome="unchanged")

            updated = (
                (
                    await session.execute(
                        update(REPOS_TABLE)
                        .where(REPOS_TABLE.c.id == existing_rec.id)
                        .values(
                            default_branch=clean_branch,
                            tracked_branches=new_tracked_branches,
                            clone_url=clone_url,
                            token_env=effective_token_env,
                            credential_profile_id=effective_profile_id,
                            webhook_secret_env=webhook_secret_env,
                            enabled=True,
                            updated_at=now,
                        )
                        .returning(REPOS_TABLE)
                    )
                )
                .mappings()
                .one()
            )
            return DiscoveredRepoUpsertResult(
                repo=repo_to_record(updated),
                outcome="enabled" if was_disabled else "updated",
                default_branch_changed=default_branch_changed,
            )

    async def disable_discovered_repo(self, repo_id: int, *, source_id: int) -> RepoRecord | None:
        now = _utc_now()
        async with self._open_session() as session, session.begin():
            row = (
                (
                    await session.execute(
                        update(REPOS_TABLE)
                        .where(
                            REPOS_TABLE.c.id == repo_id,
                            REPOS_TABLE.c.discovery_source_id == source_id,
                            REPOS_TABLE.c.enabled.is_(True),
                        )
                        .values(enabled=False, updated_at=now)
                        .returning(REPOS_TABLE)
                    )
                )
                .mappings()
                .one_or_none()
            )
            return repo_to_record(row) if row is not None else None

    async def record_discovery_source_sync_result(
        self,
        source_id: int,
        *,
        synced_at: datetime,
        next_sync_at: datetime | None,
        discovered_count: int,
        registered_count: int,
        disabled_count: int,
        error: str | None = None,
        failed: bool = False,
        clear_sync_request_before: datetime | None = None,
    ) -> None:
        when = ensure_utc(synced_at) or _utc_now()
        next_at = ensure_utc(next_sync_at)
        err_val = truncate_error_message(error) if error else None
        clear_before = ensure_utc(clear_sync_request_before)
        values: dict[str, Any] = {
            "last_synced_at": when,
            "last_error": err_val,
            "next_sync_at": next_at,
            "sync_failure_count": (func.coalesce(DISCOVERY_SOURCES_TABLE.c.sync_failure_count, 0) + 1 if failed else 0),
            "updated_at": when,
        }
        if not failed:
            values["last_discovered_count"] = max(0, int(discovered_count))
            values["last_registered_count"] = max(0, int(registered_count))
            values["last_disabled_count"] = max(0, int(disabled_count))
        if clear_before is not None:
            values["sync_requested_at"] = case(
                (DISCOVERY_SOURCES_TABLE.c.sync_requested_at <= clear_before, None),
                else_=DISCOVERY_SOURCES_TABLE.c.sync_requested_at,
            )
        async with self._open_session() as session, session.begin():
            await session.execute(
                update(DISCOVERY_SOURCES_TABLE).where(DISCOVERY_SOURCES_TABLE.c.id == source_id).values(**values)
            )

    async def append_audit_event(
        self,
        *,
        actor: str,
        action: str,
        target_type: str,
        target_id: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        now = _utc_now()
        async with self._open_session() as session, session.begin():
            await session.execute(
                pg_insert(AUDIT_EVENTS_TABLE).values(
                    actor=actor.strip() or "worker-indexer:discovery",
                    action=action.strip(),
                    target_type=target_type.strip(),
                    target_id=str(target_id),
                    details=dict(details) if details else {},
                    created_at=now,
                )
            )

    # --- Leader Lock ---

    def leader_lock(self, lock_key: int = POLLER_LEADER_LOCK_KEY) -> AbstractAsyncContextManager[bool]:
        @asynccontextmanager
        async def _lock_on_engine(engine: AsyncEngine) -> AsyncGenerator[bool]:
            async with engine.connect() as conn:
                acquired = False
                try:
                    acquired = bool(
                        (await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_key})).scalar()
                    )
                    await conn.commit()
                    yield acquired
                finally:
                    if acquired:
                        try:
                            await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key})
                            await conn.commit()
                        except BaseException:
                            await conn.invalidate()
                            raise

        @asynccontextmanager
        async def _ctx() -> AsyncGenerator[bool]:
            if self._engine is not None:
                async with _lock_on_engine(self._engine) as acquired:
                    yield acquired
                return

            async with self._open_session() as session:
                bind = getattr(session, "bind", None)
                if bind is not None and callable(getattr(bind, "connect", None)):
                    async with _lock_on_engine(cast(AsyncEngine, bind)) as acquired:
                        yield acquired
                    return

                acquired = False
                try:
                    acquired = bool(
                        (await session.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_key})).scalar()
                    )
                    if callable(getattr(session, "commit", None)):
                        await session.commit()
                    yield acquired
                finally:
                    if acquired:
                        try:
                            await session.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key})
                            if callable(getattr(session, "commit", None)):
                                await session.commit()
                        except BaseException:
                            if callable(getattr(session, "invalidate", None)):
                                await session.invalidate()
                            elif callable(getattr(session, "close", None)):
                                await session.close()
                            raise

        return _ctx()

    def repo_lock(self, repo_id: int) -> AbstractAsyncContextManager[bool]:
        """Non-blocking session-level per-repo advisory lock coordinating snapshot pruning with claim_next_job."""
        return self.leader_lock(_repo_prune_lock_key(repo_id))


__all__ = ["PostgresWorkerIndexerRepository"]
