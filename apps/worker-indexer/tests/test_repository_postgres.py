"""Tests for PostgresWorkerIndexerRepository, SQL SKIP LOCKED queue semantics, and live PostgreSQL 18 integration."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import OperationalError

from factory_core.db.engine import create_async_db_engine
from factory_core.db.types import SnapshotCreate
from worker_indexer.db.migrate import run_downgrade, run_upgrade
from worker_indexer.db.models import (
    AUDIT_EVENTS_TABLE,
    DISCOVERY_SOURCES_TABLE,
    REPOS_TABLE,
    IndexJob,
    RepoPollState,
    Snapshot,
)
from worker_indexer.repositories import PostgresWorkerIndexerRepository

if TYPE_CHECKING:
    from fakes import InMemoryWorkerIndexerRepository


def _new_fake_store(*, clock: Any = None) -> InMemoryWorkerIndexerRepository:
    mod = sys.modules.get("worker_indexer_test_fakes")
    if mod is None:
        spec = importlib.util.spec_from_file_location("worker_indexer_test_fakes", Path(__file__).with_name("fakes.py"))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["worker_indexer_test_fakes"] = mod
        spec.loader.exec_module(mod)
    cls = cast("type[InMemoryWorkerIndexerRepository]", mod.InMemoryWorkerIndexerRepository)
    return cls() if clock is None else cls(clock=clock)


_TEST_DB_URL = os.environ.get("EIDOS_FACTORY_TEST_DATABASE_URL", "").strip()


def _make_snapshot(repo_id: int, sha: str, *, suffix: str = "1") -> SnapshotCreate:
    return SnapshotCreate(
        repo_id=repo_id,
        commit_sha=sha,
        branch="main",
        schema_version="v3",
        embedding_schema_version="harrier-v1",
        uncompressed_sha256=(suffix * 64)[:64],
        uncompressed_bytes=4096,
        zstd_object_key=f"snapshots/repo-{repo_id}/{sha}/v3_harrier-v1/{(suffix * 16)[:16]}/index.db.zst",
        zstd_sha256="b" * 64,
        zstd_bytes=1024,
        gzip_object_key=f"snapshots/repo-{repo_id}/{sha}/v3_harrier-v1/{(suffix * 16)[:16]}/index.db.gz",
        gzip_sha256="c" * 64,
        gzip_bytes=1536,
        has_embeddings=True,
        build_duration_ms=250,
    )


class _FakeMappingsResult:
    def __init__(self, items: list[dict[str, Any]], one: dict[str, Any] | None) -> None:
        self._items = items
        self._one = one

    def all(self) -> list[dict[str, Any]]:
        return self._items

    def one(self) -> dict[str, Any]:
        assert self._one is not None
        return self._one

    def one_or_none(self) -> dict[str, Any] | None:
        return self._one


class _FakeResult:
    def __init__(
        self,
        *,
        scalar: Any = None,
        scalars: list[Any] | None = None,
        rows: list[Any] | None = None,
        one: Any = None,
        mapping: dict[str, Any] | None = None,
        mappings_list: list[dict[str, Any]] | None = None,
        rowcount: int = 1,
    ) -> None:
        self._scalar = scalar
        self._scalars = scalars if scalars is not None else ([] if scalar is None else [scalar])
        self._rows = rows if rows is not None else ([] if one is None else [one])
        self._one = one
        self._mapping = mapping
        self._mappings_list = mappings_list if mappings_list is not None else ([] if mapping is None else [mapping])
        self.rowcount = rowcount

    def scalar(self) -> Any:
        return self._scalar

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def one(self) -> Any:
        return self._one

    def one_or_none(self) -> Any:
        return self._one

    def all(self) -> list[Any]:
        return self._rows

    def scalars(self) -> _FakeScalarsResult:
        return _FakeScalarsResult(self._scalars)

    def mappings(self) -> _FakeMappingsResult:
        return _FakeMappingsResult(self._mappings_list, self._mapping)


class _FakeScalarsResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return self._items


class _FakeAsyncSession:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.executed_sql: list[str] = []

    async def __aenter__(self) -> _FakeAsyncSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    def begin(self) -> _FakeAsyncSession:
        return self

    def begin_nested(self) -> _FakeAsyncSession:
        return self

    async def flush(self) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> _FakeResult:
        del params
        compiled = str(stmt.compile(dialect=postgresql.dialect())) if hasattr(stmt, "compile") else str(stmt)
        self.executed_sql.append(compiled)
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _pg_repo_with(responses: list[Any]) -> tuple[PostgresWorkerIndexerRepository, list[_FakeAsyncSession]]:
    sessions: list[_FakeAsyncSession] = []
    queue = list(responses)

    @asynccontextmanager
    async def _factory() -> AsyncGenerator[_FakeAsyncSession]:
        sess = _FakeAsyncSession(queue)
        sessions.append(sess)
        try:
            yield sess
        finally:
            queue[:] = sess._responses

    return PostgresWorkerIndexerRepository(session_factory=_factory), sessions


@pytest.mark.invariant
def test_job_queue_claim_heartbeat_recovery_backoff_and_coalescing() -> None:
    """INV-JOB-QUEUE-SKIP-LOCKED-AND-COALESCE: verify FOR UPDATE SKIP LOCKED claiming, single-repo advisory lock
    discipline, per-repo running exclusivity, fenced heartbeats/completion/failure, race-free crash recovery and
    exponential backoff, commit coalescing with attempt/error reset, and pooled leader_lock invalidation.
    """

    async def _run() -> None:
        clock = [datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)]
        store = _new_fake_store(clock=lambda: clock[0])
        repo_a = await store.create_repo(forge="github", slug="acme/alpha")
        repo_b = await store.create_repo(forge="github", slug="acme/beta")

        # 1. Commit coalescing collapses rapid pushes into one queued row with latest SHA & highest priority
        j1 = await store.enqueue_job(repo_a.id, requested_sha="1" * 40, trigger_source="webhook", priority=100)
        j2 = await store.enqueue_job(repo_a.id, requested_sha="2" * 40, trigger_source="webhook", priority=50)
        assert j2.id == j1.id and j2.requested_sha == "2" * 40 and j2.priority == 50

        jb = await store.enqueue_job(repo_b.id, requested_sha="9" * 40, trigger_source="poll", priority=200)
        claimed_a = await store.claim_next_job("worker-1", lease_seconds=60)
        assert claimed_a is not None and claimed_a.id == j1.id and claimed_a.attempts == 1

        # 2. Per-repo running exclusivity skips repo_a's queued row while claimed_a is running
        j_next_a = await store.enqueue_job(repo_a.id, requested_sha="3" * 40, trigger_source="webhook", priority=10)
        assert j_next_a.id != claimed_a.id
        claimed_b = await store.claim_next_job("worker-2", lease_seconds=60)
        assert claimed_b is not None and claimed_b.id == jb.id
        assert await store.claim_next_job("worker-3", lease_seconds=60) is None

        # 3. Fenced heartbeat & atomic commit with monotonic update_latest
        assert await store.heartbeat_job(claimed_a.id, "worker-1", 1, lease_seconds=120) is True
        assert await store.heartbeat_job(claimed_a.id, "worker-evil", 1, lease_seconds=120) is False
        assert await store.heartbeat_job(claimed_a.id, "worker-1", 99, lease_seconds=120) is False
        assert (
            await store.commit_snapshot_and_complete_job(
                claimed_a.id, "worker-evil", 1, _make_snapshot(repo_a.id, "2" * 40), update_latest=True
            )
            is None
        )
        snap_head = await store.commit_snapshot_and_complete_job(
            claimed_a.id, "worker-1", 1, _make_snapshot(repo_a.id, "2" * 40, suffix="a"), update_latest=True
        )
        assert snap_head is not None and snap_head.is_latest is True

        claimed_a2 = await store.claim_next_job("worker-1", lease_seconds=60)
        assert claimed_a2 is not None and claimed_a2.id == j_next_a.id
        snap_old = await store.commit_snapshot_and_complete_job(
            claimed_a2.id, "worker-1", 1, _make_snapshot(repo_a.id, "0" * 40, suffix="b"), update_latest=False
        )
        assert snap_old is not None and snap_old.is_latest is False
        latest_now = await store.get_latest_snapshot(repo_a.id)
        assert latest_now is not None and latest_now.id == snap_head.id

        # 4. Superseded failure cancels without unique conflict
        j_newer_b = await store.enqueue_job(repo_b.id, requested_sha="8" * 40, trigger_source="webhook")
        assert await store.fail_job(claimed_b.id, "worker-2", 1, "timeout", retry_delay_seconds=10) is True
        sup = await store.get_job(claimed_b.id)
        assert sup is not None and sup.status == "cancelled"

        # 5. Crash recovery + exponential backoff to permanent failed
        run_b1 = await store.claim_next_job("w-crash", lease_seconds=30)
        assert run_b1 is not None and run_b1.id == j_newer_b.id and run_b1.attempts == 1
        clock[0] += timedelta(seconds=31)
        assert await store.reclaim_expired_jobs(base_backoff_seconds=30) == 1
        assert await store.claim_next_job("w-2", lease_seconds=30) is None
        clock[0] += timedelta(seconds=30)
        run_b2 = await store.claim_next_job("w-crash-2", lease_seconds=30)
        assert run_b2 is not None and run_b2.attempts == 2
        clock[0] += timedelta(seconds=31)
        assert await store.reclaim_expired_jobs(base_backoff_seconds=30) == 1
        clock[0] += timedelta(seconds=60)
        run_b3 = await store.claim_next_job("w-crash-3", lease_seconds=30)
        assert run_b3 is not None and run_b3.attempts == 3
        clock[0] += timedelta(seconds=31)
        assert await store.reclaim_expired_jobs(base_backoff_seconds=30) == 1
        failed_b = await store.get_job(j_newer_b.id)
        assert failed_b is not None and failed_b.status == "failed"

        # 6. Coalescing fresh push onto failed+requeued job resets attempts & error_message
        repo_c = await store.create_repo(forge="github", slug="acme/gamma")
        jc = await store.enqueue_job(repo_c.id, requested_sha="4" * 40, trigger_source="webhook", max_attempts=3)
        jc_r1 = await store.claim_next_job("w-c", lease_seconds=60)
        assert jc_r1 is not None
        assert await store.fail_job(jc_r1.id, "w-c", 1, "transient err", retry_delay_seconds=30) is True
        jc_fresh = await store.enqueue_job(repo_c.id, requested_sha="5" * 40, trigger_source="webhook", max_attempts=4)
        assert jc_fresh.id == jc.id and jc_fresh.attempts == 0 and jc_fresh.max_attempts == 4
        assert jc_fresh.error_message is None

        # 7. Verify PostgresWorkerIndexerRepository SQL compiles FOR UPDATE SKIP LOCKED without advisory lock in WHERE
        now = clock[0]
        claimed_row = IndexJob(
            id=22,
            repo_id=7,
            requested_sha="a" * 40,
            branch="main",
            trigger_source="webhook",
            status="running",
            priority=50,
            attempts=1,
            max_attempts=3,
            run_after=now,
            worker_id="w-1",
            lease_expires_at=now + timedelta(minutes=5),
            started_at=now,
            created_at=now,
            updated_at=now,
        )
        pg_claim, claim_sessions = _pg_repo_with(
            [
                _FakeResult(one=(21, 5)),
                _FakeResult(scalar=False),  # advisory lock contended -> savepoint rollback + skip!
                _FakeResult(one=(22, 7)),
                _FakeResult(scalar=True),
                _FakeResult(scalar=claimed_row),
            ]
        )
        pg_claimed = await pg_claim.claim_next_job("w-1", lease_seconds=300)
        assert pg_claimed is not None and pg_claimed.id == 22 and pg_claimed.repo_id == 7
        sql_list = claim_sessions[0].executed_sql
        assert "FOR UPDATE SKIP LOCKED" in sql_list[0]
        assert "pg_try_advisory_xact_lock" not in sql_list[0]
        assert "pg_try_advisory_xact_lock" in sql_list[1]
        assert "NOT IN" in sql_list[2]

    asyncio.run(_run())


def test_postgres_worker_repository_full_sql_paths_and_leader_lock_invalidation() -> None:
    """Exercise all PostgresWorkerIndexerRepository SQL paths, repo_poll_state LEFT JOIN/upsert, and leader_lock."""
    now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)

    with pytest.raises(ValueError, match="engine or session_factory"):
        PostgresWorkerIndexerRepository()

    async def _run() -> None:
        # check_health (session_factory success/failure + engine path)
        repo_ok, _ = _pg_repo_with([_FakeResult(scalar=1)])
        assert await repo_ok.check_health() is True
        repo_down, _ = _pg_repo_with([OperationalError("SELECT 1", {}, Exception("down"))])
        assert await repo_down.check_health() is False

        # Settings, repos LEFT JOIN repo_poll_state, and record_repo_poll_result atomic upsert (ZERO writes to repos!)
        settings_map: dict[str, Any] = {
            "id": 1,
            "enable_embeddings": True,
            "default_history_depth": 500,
            "default_max_snapshots": 5,
            "default_poll_interval_seconds": 300,
            "public_api_url": None,
            "default_rate_limit_rpm": 120,
            "presigned_redirect_enabled": False,
            "presigned_ttl_seconds": 300,
            "updated_at": now,
        }
        repo_map: dict[str, Any] = {
            "id": 1,
            "forge": "github",
            "slug": "acme/app",
            "default_branch": "main",
            "clone_url": None,
            "token_env": None,
            "webhook_secret_env": None,
            "enabled": True,
            "index_enabled": True,
            "history_depth": None,
            "max_snapshots": None,
            "poll_interval_seconds": None,
            "last_polled_at": None,
            "last_remote_sha": None,
            "poll_failure_count": 0,
            "next_poll_at": None,
            "created_at": now,
            "updated_at": now,
        }
        poll_row = RepoPollState(
            repo_id=1,
            last_polled_at=now,
            last_remote_sha="a" * 40,
            poll_failure_count=1,
            next_poll_at=now + timedelta(minutes=5),
            updated_at=now,
        )
        pg_basic, basic_sessions = _pg_repo_with(
            [
                _FakeResult(mapping=settings_map),
                _FakeResult(mapping=repo_map),
                _FakeResult(mappings_list=[repo_map]),
                _FakeResult(scalar=None),  # record_repo_poll_result advisory lock BEFORE SELECT repos
                _FakeResult(mapping=repo_map),
                _FakeResult(scalar=poll_row),
                _FakeResult(scalar=None),  # record_repo_poll_result missing repo advisory lock
                _FakeResult(mapping=None),
            ]
        )
        assert (await pg_basic.get_server_settings()) is not None
        assert (await pg_basic.get_repo(1)) is not None
        assert len(await pg_basic.list_repos_due_for_poll(now=now)) == 1
        assert "LEFT OUTER JOIN repo_poll_state" in basic_sessions[2].executed_sql[0]

        polled = await pg_basic.record_repo_poll_result(
            1, next_poll_at=now + timedelta(minutes=5), last_remote_sha="a" * 40, failed=True
        )
        assert polled.poll_failure_count == 1 and polled.last_remote_sha == "a" * 40
        assert "pg_advisory_xact_lock" in basic_sessions[3].executed_sql[0]
        assert "FROM repos" in basic_sessions[3].executed_sql[1]
        poll_upsert_sql = basic_sessions[3].executed_sql[2]
        assert "INSERT INTO repo_poll_state" in poll_upsert_sql
        assert "ON CONFLICT (repo_id) DO UPDATE" in poll_upsert_sql
        assert "UPDATE repos" not in "\n".join(s for sess in basic_sessions for s in sess.executed_sql)

        with pytest.raises(KeyError, match="not found"):
            await pg_basic.record_repo_poll_result(99, next_poll_at=now)
        assert "pg_advisory_xact_lock" in basic_sessions[4].executed_sql[0]
        assert "INSERT INTO repo_poll_state" not in "\n".join(basic_sessions[4].executed_sql)

        # Snapshots: get_latest, commit_snapshot, list_all_snapshot_object_keys, prune_old_snapshots
        snap_new = Snapshot(
            id=10,
            repo_id=1,
            commit_sha="a" * 40,
            branch="main",
            schema_version="v3",
            embedding_schema_version="harrier-v1",
            uncompressed_sha256="1" * 64,
            uncompressed_bytes=2048,
            zstd_object_key="snapshots/repo-1/a/index.db.zst",
            zstd_sha256="a" * 64,
            zstd_bytes=512,
            gzip_object_key="snapshots/repo-1/a/index.db.gz",
            gzip_sha256="b" * 64,
            gzip_bytes=768,
            has_embeddings=True,
            is_latest=True,
            built_at=now,
            build_duration_ms=100,
        )
        snap_old = Snapshot(
            id=9,
            repo_id=1,
            commit_sha="0" * 40,
            branch="main",
            schema_version="v3",
            embedding_schema_version="harrier-v1",
            uncompressed_sha256="0" * 64,
            uncompressed_bytes=1024,
            zstd_object_key="snapshots/repo-1/0/index.db.zst",
            zstd_sha256="c" * 64,
            zstd_bytes=256,
            gzip_object_key="snapshots/repo-1/0/index.db.gz",
            gzip_sha256="d" * 64,
            gzip_bytes=384,
            has_embeddings=False,
            is_latest=False,
            built_at=now - timedelta(hours=1),
            build_duration_ms=50,
        )
        pg_snaps, snap_sessions = _pg_repo_with(
            [
                _FakeResult(scalar=snap_new),  # get_latest_snapshot
                _FakeResult(scalar=None),  # commit_snapshot advisory lock
                _FakeResult(scalar=1),  # repo exists
                _FakeResult(rowcount=1),  # clear is_latest
                _FakeResult(scalar=snap_new),  # upsert snapshot
                _FakeResult(scalar=None),  # commit_snapshot missing repo advisory lock
                _FakeResult(scalar=None),  # repo missing -> KeyError
                _FakeResult(rows=[("snapshots/repo-1/a/index.db.zst", "snapshots/repo-1/a/index.db.gz")]),
                _FakeResult(scalar=None),  # prune advisory lock
                _FakeResult(scalars=[snap_new, snap_old]),  # prune select
                _FakeResult(rowcount=1),  # prune delete
                _FakeResult(scalar=None),  # prune empty advisory lock
                _FakeResult(scalars=[snap_new]),  # prune nothing to drop
            ]
        )
        assert (await pg_snaps.get_latest_snapshot(1)) is not None
        assert (await pg_snaps.commit_snapshot(_make_snapshot(1, "a" * 40), update_latest=True)).id == 10
        assert "pg_advisory_xact_lock" in snap_sessions[1].executed_sql[0]
        assert "FROM repos" in snap_sessions[1].executed_sql[1]
        with pytest.raises(KeyError, match="not found"):
            await pg_snaps.commit_snapshot(_make_snapshot(999, "a" * 40))
        assert "pg_advisory_xact_lock" in snap_sessions[2].executed_sql[0]
        assert "INSERT INTO snapshots" not in "\n".join(snap_sessions[2].executed_sql)
        assert len(await pg_snaps.list_all_snapshot_object_keys()) == 2
        pruned = await pg_snaps.prune_old_snapshots(1, max_snapshots=1)
        assert pruned == ["snapshots/repo-1/0/index.db.gz", "snapshots/repo-1/0/index.db.zst"]
        assert await pg_snaps.prune_old_snapshots(1, max_snapshots=2) == []
        with pytest.raises(ValueError, match="max_snapshots"):
            await pg_snaps.prune_old_snapshots(1, max_snapshots=0)

        # Job enqueue (via pure-SQL enqueue_index_job_in_session), heartbeat, commit, fail, reclaim, queue stats
        running_m = IndexJob(
            id=50,
            repo_id=1,
            requested_sha="a" * 40,
            branch="main",
            trigger_source="poll",
            status="running",
            priority=100,
            attempts=1,
            max_attempts=3,
            run_after=now,
            worker_id="w-1",
            lease_expires_at=now - timedelta(seconds=10),
            created_at=now,
            updated_at=now,
        )
        enqueue_job_map: dict[str, Any] = {
            "id": 50,
            "repo_id": 1,
            "requested_sha": "a" * 40,
            "branch": "main",
            "trigger_source": "poll",
            "status": "queued",
            "priority": 100,
            "attempts": 0,
            "max_attempts": 3,
            "run_after": now,
            "worker_id": None,
            "lease_expires_at": None,
            "started_at": None,
            "finished_at": None,
            "snapshot_id": None,
            "error_message": None,
            "created_at": now,
            "updated_at": now,
        }
        exhausted_m = IndexJob(
            id=51,
            repo_id=1,
            requested_sha="a" * 40,
            branch="main",
            trigger_source="poll",
            status="running",
            priority=100,
            attempts=3,
            max_attempts=3,
            run_after=now,
            worker_id="w-1",
            lease_expires_at=now - timedelta(seconds=10),
            created_at=now,
            updated_at=now,
        )
        pg_jobs, job_sessions = _pg_repo_with(
            [
                _FakeResult(scalar=None),  # enqueue advisory lock
                _FakeResult(scalar="main"),  # enqueue repo default_branch lookup
                _FakeResult(mapping=enqueue_job_map),  # enqueue pure-SQL upsert returning mapping
                _FakeResult(rowcount=1),  # heartbeat
                _FakeResult(scalar=1),  # commit job_repo_id
                _FakeResult(scalar=None),  # commit advisory lock
                _FakeResult(scalar=running_m),  # commit fenced job
                _FakeResult(scalar=1),  # commit repo exists check AFTER advisory lock
                _FakeResult(rowcount=1),  # clear is_latest
                _FakeResult(scalar=snap_new),  # upsert snapshot
                _FakeResult(scalar=1),  # commit repo-deleted job_repo_id
                _FakeResult(scalar=None),  # commit repo-deleted advisory lock
                _FakeResult(scalar=running_m),  # commit repo-deleted fenced job
                _FakeResult(scalar=None),  # repo deleted concurrently -> cancel job, zero snapshot insert!
                _FakeResult(scalar=None),  # commit missing job -> None
                _FakeResult(scalar=1),  # fail requeue job_repo_id
                _FakeResult(scalar=None),  # fail advisory lock
                _FakeResult(scalar=running_m),  # fail fenced job
                _FakeResult(scalar=None),  # no newer queued
                _FakeResult(rowcount=1),  # requeue update
                _FakeResult(scalar=1),  # fail superseded job_repo_id
                _FakeResult(scalar=None),
                _FakeResult(scalar=running_m),
                _FakeResult(scalar=99),  # newer queued exists -> cancelled
                _FakeResult(scalar=1),  # fail exhausted job_repo_id
                _FakeResult(scalar=None),
                _FakeResult(scalar=exhausted_m),  # attempts >= max_attempts -> failed
                _FakeResult(scalar=None),  # fail missing job -> False
                _FakeResult(rows=[(50, 1)]),  # reclaim 1: superseded
                _FakeResult(scalar=True),
                _FakeResult(scalar=running_m),
                _FakeResult(scalar=99),
                _FakeResult(rows=[(50, 1)]),  # reclaim 2: requeue with backoff
                _FakeResult(scalar=True),
                _FakeResult(scalar=running_m),
                _FakeResult(scalar=None),
                _FakeResult(rowcount=1),
                _FakeResult(rows=[(51, 1)]),  # reclaim 3: exhausted -> failed
                _FakeResult(scalar=True),
                _FakeResult(scalar=exhausted_m),
                _FakeResult(scalar=5),  # stats repos_total
                _FakeResult(scalar=4),  # stats repos_enabled
                _FakeResult(scalar=10),  # stats snapshots_total
                _FakeResult(scalar=2),  # stats active_tokens
                _FakeResult(rows=[("queued", 1), ("running", 2)]),  # stats jobs
                _FakeResult(scalar=True),  # leader_lock session fallback acquire
                _FakeResult(scalar=True),  # leader_lock session fallback unlock
            ]
        )
        enqueued = await pg_jobs.enqueue_job(1, requested_sha="a" * 40, trigger_source="poll")
        assert enqueued.id == 50 and enqueued.attempts == 0
        assert "attempts = 0" in job_sessions[0].executed_sql[2]
        assert await pg_jobs.heartbeat_job(50, "w-1", 1, lease_seconds=60) is True
        assert (await pg_jobs.commit_snapshot_and_complete_job(50, "w-1", 1, _make_snapshot(1, "a" * 40))) is not None
        assert "pg_advisory_xact_lock" in job_sessions[2].executed_sql[1]
        assert "FROM repos" in job_sessions[2].executed_sql[3]

        # Concurrent delete_repo guard: missing repo aborts cleanly without inserting an orphaned snapshot row
        running_m.status = "running"
        assert (await pg_jobs.commit_snapshot_and_complete_job(50, "w-1", 1, _make_snapshot(1, "a" * 40))) is None
        assert running_m.status == "cancelled"
        assert "deleted" in (running_m.error_message or "")
        assert "pg_advisory_xact_lock" in job_sessions[3].executed_sql[1]
        assert "INSERT INTO snapshots" not in "\n".join(job_sessions[3].executed_sql)

        assert (await pg_jobs.commit_snapshot_and_complete_job(999, "w-1", 1, _make_snapshot(1, "a" * 40))) is None

        running_m.status = "running"
        assert await pg_jobs.fail_job(50, "w-1", 1, "transient", retry_delay_seconds=15) is True
        running_m.status = "running"
        assert await pg_jobs.fail_job(50, "w-1", 1, "superseded", retry_delay_seconds=15) is True
        assert running_m.status == "cancelled"
        exhausted_m.status = "running"
        assert await pg_jobs.fail_job(51, "w-1", 3, "exhausted", retry_delay_seconds=15) is True
        assert exhausted_m.status == "failed"
        assert await pg_jobs.fail_job(999, "w-1", 1, "missing") is False

        running_m.status = "running"
        assert await pg_jobs.reclaim_expired_jobs(base_backoff_seconds=30) == 1
        assert running_m.status == "cancelled"
        running_m.status = "running"
        assert await pg_jobs.reclaim_expired_jobs(base_backoff_seconds=30) == 1
        exhausted_m.status = "running"
        assert await pg_jobs.reclaim_expired_jobs(base_backoff_seconds=30) == 1
        assert exhausted_m.status == "failed"

        stats = await pg_jobs.get_queue_stats()
        assert stats.repos_total == 5 and stats.jobs_running == 2
        async with pg_jobs.leader_lock() as held:
            assert held is True

        # Validation guards
        with pytest.raises(ValueError, match="worker_id"):
            await pg_jobs.claim_next_job("   ")
        with pytest.raises(ValueError, match="lease_seconds"):
            await pg_jobs.claim_next_job("w-1", lease_seconds=0)
        with pytest.raises(ValueError, match="lease_seconds"):
            await pg_jobs.heartbeat_job(1, "w-1", 1, lease_seconds=0)

        # Engine-backed check_health + leader_lock connection invalidation on CancelledError
        class _FakeConn:
            def __init__(self, *, fail_unlock: bool) -> None:
                self.fail_unlock = fail_unlock
                self.invalidated = False
                self.committed = 0

            async def __aenter__(self) -> _FakeConn:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

            async def execute(self, stmt: Any, _params: Any = None) -> _FakeResult:
                if "SELECT 1" in str(stmt):
                    return _FakeResult(scalar=1)
                if "pg_advisory_unlock" in str(stmt) and self.fail_unlock:
                    raise asyncio.CancelledError
                return _FakeResult(scalar=True)

            async def commit(self) -> None:
                self.committed += 1

            async def invalidate(self) -> None:
                self.invalidated = True

        class _FakeEngine:
            def __init__(self, conn: _FakeConn) -> None:
                self._conn = conn

            def connect(self) -> _FakeConn:
                return self._conn

        conn_ok = _FakeConn(fail_unlock=False)
        pg_eng_ok = PostgresWorkerIndexerRepository(engine=cast(Any, _FakeEngine(conn_ok)))
        assert await pg_eng_ok.check_health() is True
        async with pg_eng_ok.leader_lock() as got_ok:
            assert got_ok is True
        assert conn_ok.invalidated is False and conn_ok.committed == 2

        conn_bad = _FakeConn(fail_unlock=True)
        pg_eng_bad = PostgresWorkerIndexerRepository(engine=cast(Any, _FakeEngine(conn_bad)))
        with pytest.raises(asyncio.CancelledError):
            async with pg_eng_bad.leader_lock() as got_bad:
                assert got_bad is True
        assert conn_bad.invalidated is True

        # Core table explicit types prevent Psycopg v3 JSONB/BIGINT binding errors
        assert isinstance(AUDIT_EVENTS_TABLE.c.details.type, JSONB)
        assert isinstance(DISCOVERY_SOURCES_TABLE.c.topic_filter.type, JSONB)
        assert REPOS_TABLE.c.id.type is not None

        # session_factory leader_lock: commit immediately after acquire, invalidate/close on unlock error, or delegate to bind.connect()
        class _FakeLockSession:
            def __init__(self, *, fail_unlock: bool = False, with_invalidate: bool = True, bind: Any = None) -> None:
                self.fail_unlock = fail_unlock
                self.committed = 0
                self.invalidated = False
                self.closed = False
                self.bind = bind
                self._with_invalidate = with_invalidate

            async def execute(self, stmt: Any, _params: Any = None) -> _FakeResult:
                if "pg_advisory_unlock" in str(stmt) and self.fail_unlock:
                    raise asyncio.CancelledError
                return _FakeResult(scalar=True)

            async def commit(self) -> None:
                self.committed += 1

            async def close(self) -> None:
                self.closed = True

            async def invalidate(self) -> None:
                self.invalidated = True

        sess_commit_ok = _FakeLockSession()

        @asynccontextmanager
        async def _lock_sess_factory_ok() -> AsyncGenerator[Any]:
            yield sess_commit_ok

        pg_sess_lock = PostgresWorkerIndexerRepository(session_factory=_lock_sess_factory_ok)
        async with pg_sess_lock.leader_lock() as held_sess:
            assert held_sess is True
            # Must commit immediately after acquire so the connection is never idle in transaction
            assert sess_commit_ok.committed == 1
        assert sess_commit_ok.committed == 2 and sess_commit_ok.invalidated is False

        sess_unlock_err = _FakeLockSession(fail_unlock=True)

        @asynccontextmanager
        async def _lock_sess_factory_err() -> AsyncGenerator[Any]:
            yield sess_unlock_err

        pg_sess_err = PostgresWorkerIndexerRepository(session_factory=_lock_sess_factory_err)
        with pytest.raises(asyncio.CancelledError):
            async with pg_sess_err.leader_lock() as held_err:
                assert held_err is True
        assert sess_unlock_err.invalidated is True

        # Real AsyncSession exposes .bind (AsyncEngine); delegate directly to bind.connect()
        bound_conn = _FakeConn(fail_unlock=False)
        sess_bound = _FakeLockSession(bind=_FakeEngine(bound_conn))

        @asynccontextmanager
        async def _lock_sess_factory_bound() -> AsyncGenerator[Any]:
            yield sess_bound

        pg_sess_bound = PostgresWorkerIndexerRepository(session_factory=_lock_sess_factory_bound)
        async with pg_sess_bound.leader_lock() as held_bound:
            assert held_bound is True
            assert bound_conn.committed == 1
        assert bound_conn.committed == 2 and sess_bound.committed == 0

        # Worker discovery repository SQL paths (due sources, list repos, upsert outcomes, disable, record sync, audit JSONB)
        ds_row_map: dict[str, Any] = {
            "id": 3,
            "forge": "github",
            "org_or_group": "acme",
            "api_base_url": None,
            "token_env": "GITHUB_TOKEN",
            "webhook_secret_env": "GITHUB_WEBHOOK_SECRET",
            "require_eidos_dir": True,
            "topic_filter": ["eidos"],
            "include_regex": None,
            "exclude_regex": None,
            "default_index_enabled": True,
            "auto_provision_webhook": False,
            "sync_interval_seconds": 3600,
            "enabled": True,
            "last_synced_at": None,
            "last_error": None,
            "last_discovered_count": 0,
            "last_registered_count": 0,
            "last_disabled_count": 0,
            "sync_requested_at": None,
            "next_sync_at": now,
            "sync_failure_count": 0,
            "created_at": now,
            "updated_at": now,
        }
        owned_repo_map = {**repo_map, "id": 11, "slug": "acme/disc", "discovery_source_id": 3}
        manual_repo_map = {**repo_map, "id": 12, "slug": "acme/manual", "discovery_source_id": None}
        disabled_repo_map = {**owned_repo_map, "enabled": False}
        pg_disc, disc_sessions = _pg_repo_with(
            [
                _FakeResult(mappings_list=[ds_row_map]),  # list_discovery_sources_due_for_sync
                _FakeResult(mappings_list=[owned_repo_map]),  # list_repos_for_discovery_source
                _FakeResult(mapping=owned_repo_map),  # upsert -> registered
                _FakeResult(mapping=None),  # upsert conflict -> skipped_manual
                _FakeResult(mapping=manual_repo_map),
                _FakeResult(mapping=None),  # upsert conflict -> unchanged
                _FakeResult(mapping={**owned_repo_map, "clone_url": "https://github.com/acme/disc.git"}),
                _FakeResult(mapping=None),  # upsert conflict -> enabled (was disabled)
                _FakeResult(mapping=disabled_repo_map),
                _FakeResult(mapping=owned_repo_map),
                _FakeResult(mapping=disabled_repo_map),  # disable_discovered_repo
                _FakeResult(rowcount=1),  # record_discovery_source_sync_result (ok)
                _FakeResult(rowcount=1),  # record_discovery_source_sync_result (failed)
                _FakeResult(rowcount=1),  # append_audit_event
            ]
        )
        assert len(await pg_disc.list_discovery_sources_due_for_sync(now=now)) == 1
        assert len(await pg_disc.list_repos_for_discovery_source(3)) == 1
        r_reg = await pg_disc.upsert_discovered_repo(
            source_id=3,
            forge="github",
            slug="acme/disc",
            default_branch="main",
            clone_url="https://github.com/acme/disc.git",
            token_env=None,
            webhook_secret_env=None,
            default_index_enabled=True,
        )
        assert r_reg.outcome == "registered"
        r_man = await pg_disc.upsert_discovered_repo(
            source_id=3,
            forge="github",
            slug="acme/manual",
            default_branch="main",
            clone_url="https://github.com/acme/manual.git",
            token_env=None,
            webhook_secret_env=None,
            default_index_enabled=True,
        )
        assert r_man.outcome == "skipped_manual"
        r_unch = await pg_disc.upsert_discovered_repo(
            source_id=3,
            forge="github",
            slug="acme/disc",
            default_branch="main",
            clone_url="https://github.com/acme/disc.git",
            token_env=None,
            webhook_secret_env=None,
            default_index_enabled=True,
        )
        assert r_unch.outcome == "unchanged"
        r_en = await pg_disc.upsert_discovered_repo(
            source_id=3,
            forge="github",
            slug="acme/disc",
            default_branch="main",
            clone_url="https://github.com/acme/disc.git",
            token_env=None,
            webhook_secret_env=None,
            default_index_enabled=True,
        )
        assert r_en.outcome == "enabled"
        dis = await pg_disc.disable_discovered_repo(11, source_id=3)
        assert dis is not None and dis.enabled is False
        await pg_disc.record_discovery_source_sync_result(
            3,
            synced_at=now,
            next_sync_at=now + timedelta(hours=1),
            discovered_count=5,
            registered_count=1,
            disabled_count=1,
            clear_sync_request_before=now,
        )
        await pg_disc.record_discovery_source_sync_result(
            3,
            synced_at=now,
            next_sync_at=now + timedelta(minutes=2),
            discovered_count=0,
            registered_count=0,
            disabled_count=0,
            error="rate limited",
            failed=True,
        )
        await pg_disc.append_audit_event(
            actor="worker-indexer:discovery",
            action="discovery.repo_registered",
            target_type="repo",
            target_id="11",
            details={"source_id": 3, "slug": "acme/disc"},
        )
        assert any("INSERT INTO audit_events" in sql for sess in disc_sessions for sql in sess.executed_sql)

    asyncio.run(_run())


@pytest.mark.postgres
@pytest.mark.skipif(
    not _TEST_DB_URL,
    reason="Set EIDOS_FACTORY_TEST_DATABASE_URL to run live PostgreSQL 18 integration tests.",
)
def test_live_postgres_worker_indexer_queue_and_fencing() -> None:
    """Live PG 18 integration test for PostgresWorkerIndexerRepository SKIP LOCKED claiming, poll state, discovery, and fencing."""
    assert _TEST_DB_URL
    run_upgrade("head", database_url=_TEST_DB_URL)
    run_downgrade("base", database_url=_TEST_DB_URL)
    run_upgrade("head", database_url=_TEST_DB_URL)

    async def _exercise() -> None:
        engine = create_async_db_engine(_TEST_DB_URL)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "TRUNCATE TABLE repo_poll_state, index_jobs, snapshots, audit_events, repos, discovery_sources "
                        "RESTART IDENTITY CASCADE"
                    )
                )
                repo_ids: list[int] = []
                for idx in range(4):
                    rid = (
                        await conn.execute(
                            text(
                                "INSERT INTO repos (forge, slug, default_branch, enabled, index_enabled) "
                                "VALUES ('github', :slug, 'main', TRUE, TRUE) "
                                "ON CONFLICT (forge, slug) DO UPDATE SET enabled = TRUE, index_enabled = TRUE "
                                "RETURNING id"
                            ),
                            {"slug": f"acme/live-worker-{idx}"},
                        )
                    ).scalar_one()
                    repo_ids.append(int(rid))

                src_id = int(
                    (
                        await conn.execute(
                            text(
                                "INSERT INTO discovery_sources "
                                "(forge, org_or_group, topic_filter, sync_interval_seconds, enabled, next_sync_at) "
                                "VALUES ('github', 'acme-live-disc', '[\"eidos\"]'::jsonb, 3600, TRUE, now() - interval '1 minute') "
                                "RETURNING id"
                            )
                        )
                    ).scalar_one()
                )

            repo_store = PostgresWorkerIndexerRepository(engine)
            assert await repo_store.check_health() is True
            due = await repo_store.list_repos_due_for_poll(limit=20)
            assert any(r.id == repo_ids[0] for r in due)

            polled = await repo_store.record_repo_poll_result(
                repo_ids[0],
                next_poll_at=datetime.now(UTC) + timedelta(minutes=5),
                last_remote_sha="1" * 40,
                failed=False,
            )
            assert polled.last_remote_sha == "1" * 40 and polled.poll_failure_count == 0

            for rid in repo_ids:
                await repo_store.enqueue_job(rid, requested_sha="1" * 40, trigger_source="poll")
                await repo_store.enqueue_job(rid, requested_sha="2" * 40, trigger_source="poll", priority=50)

            claimed = await asyncio.gather(
                *[repo_store.claim_next_job(f"live-w-{i}", lease_seconds=60) for i in range(6)]
            )
            non_null = [j for j in claimed if j is not None]
            assert len(non_null) == 4 and len({j.repo_id for j in non_null}) == 4

            j0 = next(j for j in non_null if j.repo_id == repo_ids[0])
            assert await repo_store.heartbeat_job(j0.id, j0.worker_id or "", j0.attempts, lease_seconds=120) is True
            assert await repo_store.heartbeat_job(j0.id, "wrong", j0.attempts, lease_seconds=120) is False
            snap = await repo_store.commit_snapshot_and_complete_job(
                j0.id, j0.worker_id or "", j0.attempts, _make_snapshot(repo_ids[0], "2" * 40), update_latest=True
            )
            assert snap is not None and snap.is_latest is True
            assert snap.zstd_object_key in await repo_store.list_all_snapshot_object_keys()

            # Discovery repository methods + JSONB append_audit_event against live PostgreSQL 18 (Psycopg v3)
            due_sources = await repo_store.list_discovery_sources_due_for_sync(limit=10)
            assert any(s.id == src_id and s.topic_filter == ("eidos",) for s in due_sources)

            reg = await repo_store.upsert_discovered_repo(
                source_id=src_id,
                forge="github",
                slug="acme-live-disc/.github",
                default_branch="main",
                clone_url="https://github.com/acme-live-disc/.github.git",
                token_env="GITHUB_TOKEN",
                webhook_secret_env="GITHUB_WEBHOOK_SECRET",
                default_index_enabled=True,
            )
            assert reg.outcome == "registered" and reg.repo.discovery_source_id == src_id

            # Manually registered repo must NOT be adopted by discovery
            manual = await repo_store.upsert_discovered_repo(
                source_id=src_id,
                forge="github",
                slug="acme/live-worker-0",
                default_branch="main",
                clone_url="https://github.com/acme/live-worker-0.git",
                token_env=None,
                webhook_secret_env=None,
                default_index_enabled=True,
            )
            assert manual.outcome == "skipped_manual" and manual.repo.discovery_source_id is None

            owned = await repo_store.list_repos_for_discovery_source(src_id)
            assert [r.id for r in owned] == [reg.repo.id]

            disabled = await repo_store.disable_discovered_repo(reg.repo.id, source_id=src_id)
            assert disabled is not None and disabled.enabled is False

            # Re-discovering re-enables the owned repo
            reenabled = await repo_store.upsert_discovered_repo(
                source_id=src_id,
                forge="github",
                slug="acme-live-disc/.github",
                default_branch="main",
                clone_url="https://github.com/acme-live-disc/.github.git",
                token_env="GITHUB_TOKEN",
                webhook_secret_env="GITHUB_WEBHOOK_SECRET",
                default_index_enabled=True,
            )
            assert reenabled.outcome == "enabled" and reenabled.repo.enabled is True

            sync_now = datetime.now(UTC)
            await repo_store.record_discovery_source_sync_result(
                src_id,
                synced_at=sync_now,
                next_sync_at=sync_now + timedelta(hours=1),
                discovered_count=1,
                registered_count=1,
                disabled_count=0,
                clear_sync_request_before=sync_now,
            )
            assert not any(s.id == src_id for s in await repo_store.list_discovery_sources_due_for_sync(limit=10))

            # Directly verify Psycopg v3 JSONB dict binding on AUDIT_EVENTS_TABLE
            await repo_store.append_audit_event(
                actor="worker-indexer:discovery",
                action="discovery.repo_registered",
                target_type="repo",
                target_id=str(reg.repo.id),
                details={"source_id": src_id, "slug": reg.repo.slug, "nested": {"ok": True}},
            )
            async with engine.connect() as conn:
                audit_details = (
                    await conn.execute(
                        text("SELECT details FROM audit_events WHERE action = 'discovery.repo_registered' LIMIT 1")
                    )
                ).scalar_one()
                assert audit_details["source_id"] == src_id and audit_details["nested"]["ok"] is True

            async with repo_store.leader_lock() as got_1:
                assert got_1 is True
                async with repo_store.leader_lock() as got_2:
                    assert got_2 is False
        finally:
            await engine.dispose()

    asyncio.run(_exercise())
