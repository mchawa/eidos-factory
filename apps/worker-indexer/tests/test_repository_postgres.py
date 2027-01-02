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


def _make_snapshot(
    repo_id: int,
    sha: str,
    *,
    suffix: str = "1",
    schema_version: str = "v3",
    portal_prefix: str | None = None,
    portal_built_at: datetime | None = None,
    portal_warning: str | None = None,
) -> SnapshotCreate:
    return SnapshotCreate(
        repo_id=repo_id,
        commit_sha=sha,
        branch="main",
        schema_version=schema_version,
        embedding_schema_version="harrier-v1",
        uncompressed_sha256=(suffix * 64)[:64],
        uncompressed_bytes=4096,
        zstd_object_key=f"snapshots/repo-{repo_id}/{sha}/{schema_version}_harrier-v1/{(suffix * 16)[:16]}/index.db.zst",
        zstd_sha256="b" * 64,
        zstd_bytes=1024,
        gzip_object_key=f"snapshots/repo-{repo_id}/{sha}/{schema_version}_harrier-v1/{(suffix * 16)[:16]}/index.db.gz",
        gzip_sha256="c" * 64,
        gzip_bytes=1536,
        has_embeddings=True,
        portal_prefix=portal_prefix,
        portal_built_at=portal_built_at,
        portal_warning=portal_warning,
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
        assert "index_jobs.repo_id NOT IN" in sql_list[2]

    asyncio.run(_run())
    # 8. Multi-branch per-(repo_id, branch) coalescing, single-mirror exclusivity, and shared-key-safe pruning
    _assert_multibranch_queue_coalescing_pruning_and_superseding_isolation()


def test_postgres_worker_repository_full_sql_paths_and_leader_lock_invalidation() -> None:
    """Exercise all PostgresWorkerIndexerRepository SQL paths, repo_poll_state LEFT JOIN/upsert, and leader_lock."""
    now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)

    with pytest.raises(ValueError, match="engine or session_factory"):
        PostgresWorkerIndexerRepository()

    async def _run() -> None:
        # check_health verifies core worker tables exist via to_regclass (session_factory + engine paths)
        repo_ok, ok_sessions = _pg_repo_with([_FakeResult(scalar=True)])
        assert await repo_ok.check_health() is True
        health_sql = ok_sessions[0].executed_sql[0]
        for tbl in ("snapshots", "index_jobs", "repo_poll_state", "repos"):
            assert f"to_regclass('{tbl}')" in health_sql
        repo_missing_tables, _ = _pg_repo_with([_FakeResult(scalar=False)])
        assert await repo_missing_tables.check_health() is False
        repo_down, _ = _pg_repo_with([OperationalError("SELECT 1", {}, Exception("down"))])
        assert await repo_down.check_health() is False

        # H17: check_health enforces bounded timeout via asyncio.wait_for and returns False on stall
        @asynccontextmanager
        async def _slow_session_factory() -> AsyncGenerator[Any]:
            class _SlowSession:
                async def execute(self, _stmt: Any) -> _FakeResult:
                    await asyncio.sleep(5.0)
                    return _FakeResult(scalar=True)

            yield _SlowSession()

        repo_slow = PostgresWorkerIndexerRepository(session_factory=_slow_session_factory)
        assert await repo_slow.check_health(timeout_seconds=0.05) is False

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
            "portal_enabled": True,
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
            "portal_enabled": False,
            "history_depth": None,
            "max_snapshots": None,
            "poll_interval_seconds": None,
            "last_polled_at": None,
            "last_remote_sha": None,
            "poll_failure_count": 0,
            "next_poll_at": None,
            "created_at": now,
            "updated_at": now,
            "github_app_id": None,
            "github_app_installation_id": None,
            "github_app_private_key_env": None,
            "github_app_private_key_file": None,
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
        got_settings = await pg_basic.get_server_settings()
        assert got_settings is not None and got_settings.portal_enabled is True
        got_repo = await pg_basic.get_repo(1)
        assert got_repo is not None and got_repo.portal_enabled is False
        assert len(await pg_basic.list_repos_due_for_poll(now=now)) == 1
        due_sql = basic_sessions[2].executed_sql[0]
        assert "LEFT OUTER JOIN repo_poll_state" in due_sql
        assert "coalesce(repos.poll_interval_seconds" in due_sql.lower()
        assert "> %(coalesce_" in due_sql or "> 0" in due_sql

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

        # Snapshots: get_latest, commit_snapshot, list_all_snapshot_object_keys, list_all_portal_prefixes, prune_old_snapshots + keep_portals dedup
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
            portal_prefix=f"portals/repo-1/{'a' * 40}",
            portal_built_at=now,
            portal_warning=None,
            is_latest=True,
            built_at=now,
            build_duration_ms=100,
        )
        snap_shared_portal = Snapshot(
            id=9,
            repo_id=1,
            commit_sha="a" * 40,
            branch="main",
            schema_version="v2",
            embedding_schema_version="harrier-v1",
            uncompressed_sha256="2" * 64,
            uncompressed_bytes=1500,
            zstd_object_key="snapshots/repo-1/a-v2/index.db.zst",
            zstd_sha256="e" * 64,
            zstd_bytes=400,
            gzip_object_key="snapshots/repo-1/a-v2/index.db.gz",
            gzip_sha256="f" * 64,
            gzip_bytes=500,
            has_embeddings=True,
            portal_prefix=f"portals/repo-1/{'a' * 40}",
            portal_built_at=now - timedelta(minutes=30),
            portal_warning=None,
            is_latest=False,
            built_at=now - timedelta(minutes=30),
            build_duration_ms=90,
        )
        snap_old = Snapshot(
            id=8,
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
            portal_prefix=f"portals/repo-1/{'0' * 40}",
            portal_built_at=now - timedelta(hours=1),
            portal_warning="minor warn",
            is_latest=False,
            built_at=now - timedelta(hours=1),
            build_duration_ms=50,
        )
        pg_snaps, snap_sessions = _pg_repo_with(
            [
                _FakeResult(scalar=snap_new),  # get_latest_snapshot
                _FakeResult(scalars=[snap_new]),  # get_branch_latest_snapshots_for_repo
                _FakeResult(scalar=None),  # commit_snapshot advisory lock
                _FakeResult(scalar=1),  # repo exists
                _FakeResult(rowcount=1),  # clear is_latest
                _FakeResult(scalar=snap_new),  # upsert snapshot
                _FakeResult(scalar=None),  # commit_snapshot missing repo advisory lock
                _FakeResult(scalar=None),  # repo missing -> KeyError
                _FakeResult(rows=[("snapshots/repo-1/a/index.db.zst", "snapshots/repo-1/a/index.db.gz")]),
                _FakeResult(scalars=[f"portals/repo-1/{'a' * 40}/", "  ", f"portals/repo-1/{'0' * 40}"]),
                _FakeResult(scalar=None),  # prune advisory lock
                _FakeResult(scalars=[snap_new, snap_shared_portal, snap_old]),  # prune select
                _FakeResult(rowcount=2),  # prune delete
                _FakeResult(scalar=None),  # prune has_running check (none -> safe to delete S3 keys)
                _FakeResult(scalar=None),  # prune advisory lock (running job defer)
                _FakeResult(scalars=[snap_new, snap_old]),  # prune select
                _FakeResult(rowcount=1),  # prune delete
                _FakeResult(scalar=77),  # prune has_running check (running job -> defer S3 delete!)
                _FakeResult(scalar=None),  # prune empty advisory lock
                _FakeResult(scalars=[snap_new]),  # prune nothing to drop
                _FakeResult(scalar=None),  # prune_branch_snapshots advisory lock
                _FakeResult(rows=[("release/active", "queued")]),  # active jobs -> skip release/active, no running
                _FakeResult(scalars=[snap_new, snap_old]),  # snapshots for repo
                _FakeResult(rowcount=1),  # delete pruned branch snapshot rows
                _FakeResult(scalar=None),  # prune_branch_snapshots advisory lock (all active -> no-op)
                _FakeResult(rows=[("main", "running")]),
            ]
        )
        latest_snap = await pg_snaps.get_latest_snapshot(1)
        assert latest_snap is not None and latest_snap.portal_prefix == f"portals/repo-1/{'a' * 40}"
        branch_snaps = await pg_snaps.get_branch_latest_snapshots_for_repo(1)
        assert list(branch_snaps.keys()) == ["main"]
        committed_snap = await pg_snaps.commit_snapshot(
            _make_snapshot(
                1,
                "a" * 40,
                portal_prefix=f"portals/repo-1/{'a' * 40}",
                portal_built_at=now,
            ),
            update_latest=True,
        )
        assert committed_snap.id == 10 and committed_snap.portal_prefix == f"portals/repo-1/{'a' * 40}"
        assert "pg_advisory_xact_lock" in snap_sessions[2].executed_sql[0]
        assert "FROM repos" in snap_sessions[2].executed_sql[1]
        assert "portal_prefix" in snap_sessions[2].executed_sql[3]
        with pytest.raises(KeyError, match="not found"):
            await pg_snaps.commit_snapshot(_make_snapshot(999, "a" * 40))
        assert "pg_advisory_xact_lock" in snap_sessions[3].executed_sql[0]
        assert "INSERT INTO snapshots" not in "\n".join(snap_sessions[3].executed_sql)
        assert len(await pg_snaps.list_all_snapshot_object_keys()) == 2
        active_prefixes = await pg_snaps.list_all_portal_prefixes()
        assert active_prefixes == {f"portals/repo-1/{'a' * 40}", f"portals/repo-1/{'0' * 40}"}
        assert "portal_prefix IS NOT NULL" in snap_sessions[5].executed_sql[0]

        # prune_old_snapshots prunes unshared snap_old portal prefix, but keeps shared snap_new portal prefix!
        pruned = await pg_snaps.prune_old_snapshots(1, max_snapshots=1)
        assert pruned == [
            f"portals/repo-1/{'0' * 40}/",
            "snapshots/repo-1/0/index.db.gz",
            "snapshots/repo-1/0/index.db.zst",
            "snapshots/repo-1/a-v2/index.db.gz",
            "snapshots/repo-1/a-v2/index.db.zst",
        ]
        assert f"portals/repo-1/{'a' * 40}/" not in pruned
        # When another job on repo_id is running, S3 deletion is deferred to OrphanGarbageCollector
        assert await pg_snaps.prune_old_snapshots(1, max_snapshots=1) == []
        assert await pg_snaps.prune_old_snapshots(1, max_snapshots=2) == []
        with pytest.raises(ValueError, match="max_snapshots"):
            await pg_snaps.prune_old_snapshots(1, max_snapshots=0)

        # prune_branch_snapshots deletes only inactive branch rows and respects shared keys & portal prefixes
        snap_old.branch = "release/deleted"
        assert await pg_snaps.prune_branch_snapshots(1, branches=[]) == []
        pruned_br = await pg_snaps.prune_branch_snapshots(1, branches=["release/deleted", "release/active"])
        assert pruned_br == [
            f"portals/repo-1/{'0' * 40}/",
            "snapshots/repo-1/0/index.db.gz",
            "snapshots/repo-1/0/index.db.zst",
        ]
        assert await pg_snaps.prune_branch_snapshots(1, branches=["main"]) == []
        snap_old.branch = "main"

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

        # Branch mismatch between fenced_job.branch ('main') and snapshot.branch ('release/2.x') raises ValueError
        from dataclasses import replace as _dc_replace

        pg_mismatch, _ = _pg_repo_with(
            [
                _FakeResult(scalar=1),  # commit job_repo_id
                _FakeResult(scalar=None),  # commit advisory lock
                _FakeResult(scalar=running_m),  # commit fenced job (branch='main')
            ]
        )
        running_m.status = "running"
        with pytest.raises(ValueError, match="does not match job branch"):
            await pg_mismatch.commit_snapshot_and_complete_job(
                50, "w-1", 1, _dc_replace(_make_snapshot(1, "a" * 40), branch="release/2.x")
            )

        # clear_last_remote_sha explicitly clears last_remote_sha to NULL in SQL upsert
        poll_cleared = RepoPollState(
            repo_id=1,
            last_polled_at=now,
            last_remote_sha=None,
            branch_heads={},
            poll_failure_count=0,
            next_poll_at=now + timedelta(minutes=5),
            updated_at=now,
        )
        pg_clr, clr_sessions = _pg_repo_with(
            [
                _FakeResult(scalar=None),  # advisory lock
                _FakeResult(mapping=repo_map),  # repo lookup
                _FakeResult(scalar=poll_cleared),  # upsert returning
            ]
        )
        cleared_rec = await pg_clr.record_repo_poll_result(
            1,
            next_poll_at=now + timedelta(minutes=5),
            branch_heads={},
            clear_last_remote_sha=True,
            failed=False,
        )
        assert cleared_rec.last_remote_sha is None
        assert "COALESCE" not in clr_sessions[0].executed_sql[2]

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

        now_ts = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)
        pg_hm, hm_sessions = _pg_repo_with(
            [
                _FakeResult(one=(3, now_ts - timedelta(seconds=95))),
                _FakeResult(scalar=2),
            ]
        )
        hm = await pg_hm.get_queue_health_metrics(now=now_ts, overdue_grace_seconds=300)
        assert hm.jobs_queued == 3
        assert hm.oldest_queued_job_age_seconds == pytest.approx(95.0)
        assert hm.repos_stale == 2
        assert "FROM index_jobs" in hm_sessions[0].executed_sql[0]
        assert "FROM repos LEFT OUTER JOIN repo_poll_state" in hm_sessions[0].executed_sql[1]
        assert "FROM server_settings" in hm_sessions[0].executed_sql[1]
        assert "next_poll_at" in hm_sessions[0].executed_sql[1]
        assert "branch_heads" in hm_sessions[0].executed_sql[1]

        pg_hm_empty, hm_empty_sessions = _pg_repo_with([_FakeResult(one=(0, None)), _FakeResult(scalar=0)])
        hm_empty = await pg_hm_empty.get_queue_health_metrics(now=now_ts, poller_enabled=False)
        assert hm_empty.jobs_queued == 0
        assert hm_empty.oldest_queued_job_age_seconds == 0.0
        assert hm_empty.repos_stale == 0
        assert "next_poll_at" not in hm_empty_sessions[0].executed_sql[1]

        async with pg_jobs.leader_lock() as held:
            assert held is True

        # Session-factory fallback repo_lock acquires and unlocks cleanly
        pg_rlock, rlock_sessions = _pg_repo_with([_FakeResult(scalar=True), _FakeResult(scalar=True)])
        async with pg_rlock.repo_lock(1) as got_rlock:
            assert got_rlock is True
        assert "pg_try_advisory_lock" in rlock_sessions[0].executed_sql[0]
        assert "pg_advisory_unlock" in rlock_sessions[0].executed_sql[1]

        # Validation guards
        with pytest.raises(ValueError, match="worker_id"):
            await pg_jobs.claim_next_job("   ")
        with pytest.raises(ValueError, match="lease_seconds"):
            await pg_jobs.claim_next_job("w-1", lease_seconds=0)
        with pytest.raises(ValueError, match="lease_seconds"):
            await pg_jobs.heartbeat_job(1, "w-1", 1, lease_seconds=0)

        # Engine-backed check_health + leader_lock + repo_lock connection invalidation on CancelledError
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
                if "to_regclass" in str(stmt):
                    return _FakeResult(scalar=True)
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

        class _StalledConn(_FakeConn):
            async def execute(self, stmt: Any, _params: Any = None) -> _FakeResult:
                del stmt
                await asyncio.sleep(5.0)
                return _FakeResult(scalar=True)

        pg_eng_stalled = PostgresWorkerIndexerRepository(engine=cast(Any, _FakeEngine(_StalledConn(fail_unlock=False))))
        assert await pg_eng_stalled.check_health(timeout_seconds=0.05) is False
        async with pg_eng_ok.leader_lock() as got_ok:
            assert got_ok is True
        async with pg_eng_ok.repo_lock(42):
            pass
        assert conn_ok.invalidated is False and conn_ok.committed == 4

        conn_bad = _FakeConn(fail_unlock=True)
        pg_eng_bad = PostgresWorkerIndexerRepository(engine=cast(Any, _FakeEngine(conn_bad)))
        with pytest.raises(asyncio.CancelledError):
            async with pg_eng_bad.leader_lock() as got_bad:
                assert got_bad is True
        assert conn_bad.invalidated is True

        conn_bad_rl = _FakeConn(fail_unlock=True)
        pg_eng_bad_rl = PostgresWorkerIndexerRepository(engine=cast(Any, _FakeEngine(conn_bad_rl)))
        with pytest.raises(asyncio.CancelledError):
            async with pg_eng_bad_rl.repo_lock(42):
                pass
        assert conn_bad_rl.invalidated is True

        # Core table explicit types prevent Psycopg v3 JSONB/BIGINT binding errors
        assert isinstance(AUDIT_EVENTS_TABLE.c.details.type, JSONB)
        assert isinstance(DISCOVERY_SOURCES_TABLE.c.topic_filter.type, JSONB)
        assert REPOS_TABLE.c.id.type is not None
        assert isinstance(REPOS_TABLE.c.tracked_branches.type, JSONB)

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
        assert "tracked_branches" in disc_sessions[2].executed_sql[0]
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

        # H9 + H12: upsert_discovered_repo migrates single-default tracked_branches on rename, preserves custom patterns,
        # and raises KeyError when repo disappears concurrently during upsert.
        renamed_single_map = {**owned_repo_map, "default_branch": "develop", "tracked_branches": ["develop"]}
        custom_multi_map = {**owned_repo_map, "default_branch": "main", "tracked_branches": ["main", "release/*"]}
        custom_renamed_map = {**custom_multi_map, "default_branch": "develop"}
        pg_h9, h9_sessions = _pg_repo_with(
            [
                _FakeResult(mapping=None),  # conflict -> select existing single-default repo
                _FakeResult(mapping={**owned_repo_map, "default_branch": "main", "tracked_branches": ["main"]}),
                _FakeResult(mapping=renamed_single_map),
                _FakeResult(mapping=None),  # conflict -> select existing multi-branch repo
                _FakeResult(mapping=custom_multi_map),
                _FakeResult(mapping=custom_renamed_map),
                _FakeResult(mapping=None),  # conflict -> repo concurrently deleted before SELECT
                _FakeResult(mapping=None),
            ]
        )
        res_single = await pg_h9.upsert_discovered_repo(
            source_id=3,
            forge="github",
            slug="acme/disc",
            default_branch="develop",
            clone_url="https://github.com/acme/disc.git",
            token_env=None,
            webhook_secret_env=None,
            default_index_enabled=True,
        )
        assert res_single.outcome == "updated" and res_single.default_branch_changed is True
        assert res_single.repo.tracked_branches == ("develop",)
        assert "tracked_branches" in h9_sessions[0].executed_sql[2]

        res_multi = await pg_h9.upsert_discovered_repo(
            source_id=3,
            forge="github",
            slug="acme/disc",
            default_branch="develop",
            clone_url="https://github.com/acme/disc.git",
            token_env=None,
            webhook_secret_env=None,
            default_index_enabled=True,
        )
        assert res_multi.outcome == "updated" and res_multi.default_branch_changed is True
        assert res_multi.repo.tracked_branches == ("main", "release/*")

        with pytest.raises(KeyError, match="deleted concurrently"):
            await pg_h9.upsert_discovered_repo(
                source_id=3,
                forge="github",
                slug="acme/disc",
                default_branch="main",
                clone_url="https://github.com/acme/disc.git",
                token_env=None,
                webhook_secret_env=None,
                default_index_enabled=True,
            )

        # H13 + L-WORKER-3: cancel_running_job and release_job_lease SQL paths
        cancel_job_m = IndexJob(
            id=80,
            repo_id=1,
            branch="main",
            trigger_source="poll",
            status="running",
            priority=100,
            attempts=1,
            max_attempts=3,
            run_after=now,
            worker_id="w-1",
            created_at=now,
            updated_at=now,
        )
        release_job_m = IndexJob(
            id=81,
            repo_id=1,
            branch="main",
            trigger_source="poll",
            status="running",
            priority=100,
            attempts=2,
            max_attempts=3,
            run_after=now,
            worker_id="w-1",
            created_at=now,
            updated_at=now,
        )
        pg_ctrl, ctrl_sessions = _pg_repo_with(
            [
                _FakeResult(scalar=1),  # cancel_running_job repo_id
                _FakeResult(scalar=None),  # advisory lock
                _FakeResult(scalar=cancel_job_m),  # fenced running row
                _FakeResult(scalar=None),  # cancel_running_job missing -> False
                _FakeResult(scalar=1),  # release_job_lease (requeue) repo_id
                _FakeResult(scalar=None),  # advisory lock
                _FakeResult(scalar=release_job_m),  # fenced running row
                _FakeResult(scalar=None),  # no newer queued -> requeue
                _FakeResult(rowcount=1),  # UPDATE back to queued
                _FakeResult(scalar=1),  # release_job_lease (superseded) repo_id
                _FakeResult(scalar=None),
                _FakeResult(scalar=release_job_m),
                _FakeResult(scalar=99),  # newer queued -> cancel
                _FakeResult(scalar=None),  # release_job_lease missing -> False
            ]
        )
        assert await pg_ctrl.cancel_running_job(80, "w-1", 1, "Repository disabled") is True
        assert cancel_job_m.status == "cancelled" and cancel_job_m.finished_at is not None
        assert await pg_ctrl.cancel_running_job(999, "w-1", 1, "missing") is False

        assert await pg_ctrl.release_job_lease(81, "w-1", 2, reason="SIGTERM") is True
        assert "greatest(index_jobs.attempts" in ctrl_sessions[2].executed_sql[4].lower()

        release_job_m.status = "running"
        assert await pg_ctrl.release_job_lease(81, "w-1", 2, reason="SIGTERM") is True
        assert release_job_m.status == "cancelled"
        assert await pg_ctrl.release_job_lease(999, "w-1", 1) is False

    asyncio.run(_run())


@pytest.mark.postgres
@pytest.mark.skipif(
    not _TEST_DB_URL,
    reason="Set EIDOS_FACTORY_TEST_DATABASE_URL to run live PostgreSQL 18 integration tests.",
)
def test_live_postgres_worker_indexer_queue_and_fencing() -> None:
    """Live PG 18 integration test for multi-branch snapshots, SKIP LOCKED queue, repo_lock, shared-key pruning, poll state, discovery, and fencing."""
    assert _TEST_DB_URL
    run_upgrade("head", database_url=_TEST_DB_URL)
    run_downgrade("base", database_url=_TEST_DB_URL)
    run_upgrade("head", database_url=_TEST_DB_URL)

    async def _exercise() -> None:
        from dataclasses import replace as _dc_replace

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
                    if idx == 0:
                        rid = (
                            await conn.execute(
                                text(
                                    "INSERT INTO repos (forge, slug, default_branch, enabled, index_enabled, "
                                    "github_app_id, github_app_installation_id, github_app_private_key_file) "
                                    "VALUES ('github', :slug, 'main', TRUE, TRUE, 101, 202, "
                                    "'/var/run/secrets/eidos-factory/github-app/private-key.pem') "
                                    "ON CONFLICT (forge, slug) DO UPDATE SET enabled = TRUE, index_enabled = TRUE, "
                                    "token_env = NULL, github_app_id = 101, github_app_installation_id = 202, "
                                    "github_app_private_key_env = NULL, "
                                    "github_app_private_key_file = '/var/run/secrets/eidos-factory/github-app/private-key.pem' "
                                    "RETURNING id"
                                ),
                                {"slug": f"acme/live-worker-{idx}"},
                            )
                        ).scalar_one()
                    elif idx == 1:
                        rid = (
                            await conn.execute(
                                text(
                                    "INSERT INTO repos (forge, slug, default_branch, enabled, index_enabled, "
                                    "github_app_id, github_app_installation_id, github_app_private_key_env) "
                                    "VALUES ('github', :slug, 'main', TRUE, TRUE, 303, 404, 'GH_APP_PRIVATE_KEY') "
                                    "ON CONFLICT (forge, slug) DO UPDATE SET enabled = TRUE, index_enabled = TRUE, "
                                    "token_env = NULL, github_app_id = 303, github_app_installation_id = 404, "
                                    "github_app_private_key_env = 'GH_APP_PRIVATE_KEY', "
                                    "github_app_private_key_file = NULL "
                                    "RETURNING id"
                                ),
                                {"slug": f"acme/live-worker-{idx}"},
                            )
                        ).scalar_one()
                    else:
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

            # Verify worker-indexer reads back github_app_* columns cleanly via get_repo and list_repos_due_for_poll
            gh_file_repo = await repo_store.get_repo(repo_ids[0])
            assert gh_file_repo is not None
            assert gh_file_repo.github_app_id == 101
            assert gh_file_repo.github_app_installation_id == 202
            assert gh_file_repo.github_app_private_key_env is None
            assert gh_file_repo.github_app_private_key_file == (
                "/var/run/secrets/eidos-factory/github-app/private-key.pem"
            )

            gh_env_repo = await repo_store.get_repo(repo_ids[1])
            assert gh_env_repo is not None
            assert gh_env_repo.github_app_id == 303
            assert gh_env_repo.github_app_installation_id == 404
            assert gh_env_repo.github_app_private_key_env == "GH_APP_PRIVATE_KEY"
            assert gh_env_repo.github_app_private_key_file is None

            due = await repo_store.list_repos_due_for_poll(limit=20)
            due_0 = next((r for r in due if r.id == repo_ids[0]), None)
            assert due_0 is not None and due_0.github_app_id == 101
            assert due_0.github_app_private_key_file == "/var/run/secrets/eidos-factory/github-app/private-key.pem"

            polled = await repo_store.record_repo_poll_result(
                repo_ids[0],
                next_poll_at=datetime.now(UTC) + timedelta(minutes=5),
                last_remote_sha="1" * 40,
                branch_heads={"main": "1" * 40, "release/2.x": "2" * 40},
                failed=False,
            )
            assert polled.last_remote_sha == "1" * 40 and polled.poll_failure_count == 0
            assert polled.branch_heads == {"main": "1" * 40, "release/2.x": "2" * 40}

            cleared = await repo_store.record_repo_poll_result(
                repo_ids[0],
                next_poll_at=datetime.now(UTC) + timedelta(minutes=5),
                branch_heads={"release/2.x": "2" * 40},
                clear_last_remote_sha=True,
                failed=False,
            )
            assert cleared.last_remote_sha is None
            assert cleared.branch_heads == {"release/2.x": "2" * 40}

            for rid in repo_ids:
                await repo_store.enqueue_job(rid, requested_sha="1" * 40, branch="main", trigger_source="poll")
                await repo_store.enqueue_job(
                    rid, requested_sha="2" * 40, branch="main", trigger_source="poll", priority=50
                )

            # Separate queued jobs per (repo_id, branch) coexist under uq_index_jobs_repo_branch_queued!
            j0_rel = await repo_store.enqueue_job(
                repo_ids[0], requested_sha="2" * 40, branch="release/2.x", trigger_source="webhook", priority=60
            )
            assert j0_rel.branch == "release/2.x"

            # Concurrency: uq_index_jobs_repo_running ensures only 1 running job per repo_id across 6 workers!
            claimed = await asyncio.gather(
                *[repo_store.claim_next_job(f"live-w-{i}", lease_seconds=60) for i in range(6)]
            )
            non_null = [j for j in claimed if j is not None]
            assert len(non_null) == 4 and len({j.repo_id for j in non_null}) == 4

            j0 = next(j for j in non_null if j.repo_id == repo_ids[0])
            assert await repo_store.heartbeat_job(j0.id, j0.worker_id or "", j0.attempts, lease_seconds=120) is True
            assert await repo_store.heartbeat_job(j0.id, "wrong", j0.attempts, lease_seconds=120) is False
            now_portal = datetime.now(UTC)
            sha_old = "1" * 40
            sha_cur = "2" * 40
            pfx_old = f"portals/repo-{repo_ids[0]}/{sha_old}"
            pfx_cur = f"portals/repo-{repo_ids[0]}/{sha_cur}"

            # Commit an older snapshot with its own portal bundle + warning, and an older schema variant sharing pfx_cur
            snap_old = await repo_store.commit_snapshot(
                _make_snapshot(
                    repo_ids[0],
                    sha_old,
                    suffix="1",
                    schema_version="v3",
                    portal_prefix=pfx_old,
                    portal_built_at=now_portal - timedelta(minutes=10),
                    portal_warning="stale warn",
                ),
                update_latest=False,
            )
            assert snap_old.portal_prefix == pfx_old
            assert snap_old.portal_built_at is not None
            assert snap_old.portal_warning == "stale warn"

            snap_shared = await repo_store.commit_snapshot(
                _make_snapshot(
                    repo_ids[0],
                    sha_cur,
                    suffix="2",
                    schema_version="v2",
                    portal_prefix=pfx_cur,
                    portal_built_at=now_portal - timedelta(minutes=5),
                    portal_warning=None,
                ),
                update_latest=False,
            )
            assert snap_shared.portal_prefix == pfx_cur

            snap = await repo_store.commit_snapshot_and_complete_job(
                j0.id,
                j0.worker_id or "",
                j0.attempts,
                _make_snapshot(
                    repo_ids[0],
                    sha_cur,
                    suffix="3",
                    schema_version="v3",
                    portal_prefix=pfx_cur,
                    portal_built_at=now_portal,
                    portal_warning=None,
                ),
                update_latest=True,
            )
            assert snap is not None and snap.is_latest is True
            assert snap.portal_prefix == pfx_cur
            assert snap.portal_built_at is not None
            assert snap.portal_warning is None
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
            assert reg.repo.tracked_branches == ("main",)

            # Manually registered repo (incl. GitHub App auth) must NOT be adopted by discovery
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

            # Holding repo_lock(repo_ids[0]) prevents claim_next_job from claiming j0_rel until released!
            async with repo_store.repo_lock(repo_ids[0]):
                assert await repo_store.claim_next_job("live-w-blocked", lease_seconds=60) is None

            # Now claim release/2.x and commit SAME commit_sha ('2'*40) and portal_prefix (pfx_cur) on release/2.x:
            # Exercises snapshots_repo_branch_commit_schema_key, uq_snapshots_repo_branch_latest, and cross-branch shared portal protection!
            claimed_rel = await repo_store.claim_next_job("live-w-rel", lease_seconds=60)
            assert claimed_rel is not None and claimed_rel.id == j0_rel.id
            snap_rel_shared = await repo_store.commit_snapshot_and_complete_job(
                claimed_rel.id,
                claimed_rel.worker_id or "",
                claimed_rel.attempts,
                _dc_replace(
                    _make_snapshot(
                        repo_ids[0],
                        sha_cur,
                        suffix="3",
                        schema_version="v3",
                        portal_prefix=pfx_cur,
                        portal_built_at=now_portal,
                        portal_warning=None,
                    ),
                    branch="release/2.x",
                ),
                update_latest=True,
            )
            assert snap_rel_shared is not None and snap_rel_shared.branch == "release/2.x"
            assert snap_rel_shared.is_latest is True
            by_branch = await repo_store.get_branch_latest_snapshots_for_repo(repo_ids[0])
            assert set(by_branch.keys()) == {"main", "release/2.x"}

            prefixes_before = await repo_store.list_all_portal_prefixes()
            assert {pfx_old, pfx_cur} <= prefixes_before

            # Prune main down to max_snapshots=1: pfx_old/ and snap_shared keys MUST be pruned, while pfx_cur/ MUST be preserved
            pruned = await repo_store.prune_old_snapshots(repo_ids[0], max_snapshots=1, branch="main")
            assert f"{pfx_old}/" in pruned
            assert f"{pfx_cur}/" not in pruned
            assert snap_old.zstd_object_key in pruned
            assert snap_shared.zstd_object_key in pruned
            assert snap.zstd_object_key not in pruned

            # Commit a newer snapshot on main (sha='4'*40), then prune main down to max_snapshots=1:
            # Drops snap row, MUST return [] (shared S3 keys AND pfx_cur/ still referenced by release/2.x!)
            await repo_store.commit_snapshot(_make_snapshot(repo_ids[0], "4" * 40, suffix="4"), update_latest=True)
            pruned_shared = await repo_store.prune_old_snapshots(repo_ids[0], max_snapshots=1, branch="main")
            assert pruned_shared == []
            assert pfx_cur in await repo_store.list_all_portal_prefixes()

            # prune_branch_snapshots drops deleted branch 'release/2.x' and NOW returns both unreferenced S3 keys AND pfx_cur/!
            pruned_rel_keys = await repo_store.prune_branch_snapshots(repo_ids[0], branches=["release/2.x"])
            assert snap_rel_shared.zstd_object_key in pruned_rel_keys
            assert f"{pfx_cur}/" in pruned_rel_keys
            assert set((await repo_store.get_branch_latest_snapshots_for_repo(repo_ids[0])).keys()) == {"main"}

            prefixes_after = await repo_store.list_all_portal_prefixes()
            assert pfx_cur not in prefixes_after
            assert pfx_old not in prefixes_after

            # Exercise get_queue_health_metrics against live PostgreSQL 18
            hm_now = datetime.now(UTC)
            hm_base = await repo_store.get_queue_health_metrics(now=hm_now, overdue_grace_seconds=300)
            assert hm_base.jobs_queued >= 0
            assert hm_base.oldest_queued_job_age_seconds >= 0.0
            await repo_store.enqueue_job(
                repo_ids[1],
                branch="main",
                trigger_source="webhook",
                run_after=hm_now - timedelta(seconds=120),
            )
            await repo_store.enqueue_job(
                repo_ids[2],
                branch="main",
                trigger_source="poll",
                run_after=hm_now + timedelta(seconds=600),
            )
            await repo_store.record_repo_poll_result(
                repo_ids[1],
                next_poll_at=hm_now + timedelta(seconds=300),
                failed=True,
                polled_at=hm_now - timedelta(seconds=60),
            )
            hm_live = await repo_store.get_queue_health_metrics(now=hm_now, overdue_grace_seconds=300)
            assert hm_live.jobs_queued >= 2
            assert hm_live.oldest_queued_job_age_seconds >= 119.0
            assert hm_live.repos_stale >= 1

            # Verify all 4 false-positive configurations report repos_stale == 0 against live PostgreSQL 18.
            fp_repo_ids: list[int] = []
            async with engine.begin() as conn:
                for slug in (
                    "acme/fp-global-off",
                    "acme/fp-repo-off",
                    "acme/fp-glob-empty",
                    "acme/fp-poller-off",
                ):
                    rid = (
                        await conn.execute(
                            text(
                                "INSERT INTO repos (forge, slug, default_branch, enabled, index_enabled) "
                                "VALUES ('github', :slug, 'main', TRUE, TRUE) "
                                "ON CONFLICT (forge, slug) DO UPDATE SET enabled = TRUE, index_enabled = TRUE "
                                "RETURNING id"
                            ),
                            {"slug": slug},
                        )
                    ).scalar_one()
                    fp_repo_ids.append(int(rid))
                await conn.execute(
                    text("UPDATE repos SET poll_interval_seconds = 0 WHERE id = :id"), {"id": fp_repo_ids[1]}
                )
                await conn.execute(
                    text("UPDATE repos SET tracked_branches = '[\"release/*\"]'::jsonb WHERE id = :id"),
                    {"id": fp_repo_ids[2]},
                )
                await conn.execute(
                    text("UPDATE repos SET poll_interval_seconds = 300 WHERE id = :id"), {"id": fp_repo_ids[3]}
                )
                # Isolate to only our 4 false-positive repos while testing global default_poll_interval_seconds = 0.
                await conn.execute(
                    text("UPDATE repos SET enabled = FALSE WHERE id != ALL(:ids)"),
                    {"ids": list(fp_repo_ids)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO server_settings (id, default_poll_interval_seconds) VALUES (1, 0) "
                        "ON CONFLICT (id) DO UPDATE SET default_poll_interval_seconds = 0"
                    )
                )
            await repo_store.record_repo_poll_result(
                fp_repo_ids[0],
                next_poll_at=hm_now - timedelta(hours=2),
                failed=True,
                polled_at=hm_now - timedelta(hours=3),
            )
            await repo_store.record_repo_poll_result(
                fp_repo_ids[1],
                next_poll_at=hm_now - timedelta(hours=2),
                failed=True,
                polled_at=hm_now - timedelta(hours=3),
            )
            await repo_store.record_repo_poll_result(
                fp_repo_ids[2],
                next_poll_at=hm_now + timedelta(seconds=300),
                branch_heads={},
                clear_last_remote_sha=True,
                failed=False,
                polled_at=hm_now - timedelta(seconds=30),
            )
            await repo_store.record_repo_poll_result(
                fp_repo_ids[3],
                next_poll_at=hm_now - timedelta(hours=2),
                branch_heads={},
                clear_last_remote_sha=True,
                failed=False,
                polled_at=hm_now - timedelta(hours=3),
            )
            hm_fp = await repo_store.get_queue_health_metrics(
                now=hm_now,
                overdue_grace_seconds=300,
                poller_enabled=False,
            )
            assert hm_fp.repos_stale == 0
            # Confirm fp-poller-off IS flagged once poller_enabled=True, while the other 3 remain excluded.
            hm_poller_on = await repo_store.get_queue_health_metrics(
                now=hm_now,
                overdue_grace_seconds=300,
                poller_enabled=True,
            )
            assert hm_poller_on.repos_stale == 1

            async with repo_store.leader_lock() as got_1:
                assert got_1 is True
                async with repo_store.leader_lock() as got_2:
                    assert got_2 is False
        finally:
            await engine.dispose()

    asyncio.run(_exercise())


def _assert_multibranch_queue_coalescing_pruning_and_superseding_isolation() -> None:
    """Shared assertions for per-(repo_id, branch) coalescing, shared-key-safe pruning, and non-superseding retries."""

    async def _run() -> None:
        clock = [datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)]
        store = _new_fake_store(clock=lambda: clock[0])
        repo = await store.create_repo(
            forge="github",
            slug="acme/multi",
            default_branch="main",
            tracked_branches=["main", "release/*"],
        )

        # 1. Separate queued jobs per branch; running job remains serialized per repo_id
        j_main = await store.enqueue_job(repo.id, requested_sha="1" * 40, branch="main", trigger_source="webhook")
        j_rel = await store.enqueue_job(repo.id, requested_sha="2" * 40, branch="release/2.x", trigger_source="webhook")
        assert j_main.id != j_rel.id
        j_main_2 = await store.enqueue_job(repo.id, requested_sha="3" * 40, branch="main", trigger_source="webhook")
        assert j_main_2.id == j_main.id

        claimed_main = await store.claim_next_job("w-1", lease_seconds=60)
        assert claimed_main is not None and claimed_main.branch == "main"
        # Single-mirror exclusivity: release/2.x waits while main is running for the same repo
        assert await store.claim_next_job("w-2", lease_seconds=60) is None

        # 2. Failing main MUST NOT cancel/supersede just because release/2.x is queued
        assert await store.fail_job(claimed_main.id, "w-1", 1, "transient err", retry_delay_seconds=10) is True
        main_after_fail = await store.get_job(claimed_main.id)
        assert main_after_fail is not None and main_after_fail.status == "queued"

        # 3. Same commit SHA on both main and release/2.x keeps independent is_latest rows sharing S3 keys
        from dataclasses import replace

        shared_snap_main = _make_snapshot(repo.id, "a" * 40, suffix="a")
        shared_snap_rel = replace(shared_snap_main, branch="release/2.x")
        s_main = await store.commit_snapshot(shared_snap_main, update_latest=True)
        s_rel = await store.commit_snapshot(shared_snap_rel, update_latest=True)
        assert s_main.id != s_rel.id
        assert (await store.get_latest_snapshot(repo.id, branch="main")) == s_main
        assert (await store.get_latest_snapshot(repo.id, branch="release/2.x")) == s_rel

        # Add a newer main snapshot so shared_snap_main becomes prunable on main
        new_main = await store.commit_snapshot(_make_snapshot(repo.id, "b" * 40, suffix="b"), update_latest=True)
        assert (await store.get_latest_snapshot(repo.id, branch="main")) == new_main
        assert (await store.get_latest_snapshot(repo.id, branch="release/2.x")) == s_rel

        # Pruning main with max_snapshots=1 drops s_main row but MUST NOT return object keys still used by s_rel!
        pruned_keys = await store.prune_old_snapshots(repo.id, max_snapshots=1, branch="main")
        assert pruned_keys == []
        assert await store.get_latest_snapshot(repo.id, branch="release/2.x") == s_rel

    asyncio.run(_run())


def test_multibranch_queue_coalescing_pruning_and_superseding_isolation() -> None:
    """Verify per-(repo_id, branch) job coalescing, shared-key-safe pruning, and non-superseding retries across branches."""
    _assert_multibranch_queue_coalescing_pruning_and_superseding_isolation()


@pytest.mark.postgres
@pytest.mark.skipif(
    not _TEST_DB_URL,
    reason="Set EIDOS_FACTORY_TEST_DATABASE_URL to run live PostgreSQL 18 integration tests.",
)
def test_live_postgres_worker_indexer_forge_credentials_and_discovery_propagation() -> None:
    """Verify worker-indexer reads FORGE_CREDENTIALS_TABLE and propagates credential_profile_id without mixing PAT."""
    from worker_indexer.db.models import FORGE_CREDENTIALS_TABLE

    run_upgrade("head", database_url=_TEST_DB_URL)

    async def _exercise() -> None:
        engine = create_async_db_engine(_TEST_DB_URL)
        try:
            async with engine.begin() as conn:
                cred_id = int(
                    (
                        await conn.execute(
                            FORGE_CREDENTIALS_TABLE.insert()
                            .values(
                                name="worker-pg-gh-app",
                                forge="github",
                                auth_kind="github_app",
                                api_base_url="https://api.github.com",
                                token_env=None,
                                github_app_id=42,
                                github_app_installation_id=99,
                                github_app_private_key_env="GH_APP_KEY",
                                github_app_private_key_file=None,
                            )
                            .returning(FORGE_CREDENTIALS_TABLE.c.id)
                        )
                    ).scalar_one()
                )
                src_id = int(
                    (
                        await conn.execute(
                            text(
                                "INSERT INTO discovery_sources (forge, org_or_group, credential_profile_id, webhook_token_env) "
                                "VALUES ('github', 'worker-pg-org', :cid, 'GH_WH_TOKEN') RETURNING id"
                            ),
                            {"cid": cred_id},
                        )
                    ).scalar_one()
                )

            repo_store = PostgresWorkerIndexerRepository(engine)
            fetched = await repo_store.get_forge_credential(cred_id)
            assert fetched is not None
            assert fetched.name == "worker-pg-gh-app"
            assert fetched.auth_kind == "github_app"
            batch = await repo_store.get_forge_credentials_by_ids([cred_id, 999999])
            assert list(batch.keys()) == [cred_id]

            # Propagate credential_profile_id with token_env=None on discovered repo insert
            res_reg = await repo_store.upsert_discovered_repo(
                source_id=src_id,
                forge="github",
                slug="worker-pg-org/discovered-svc",
                default_branch="main",
                clone_url="https://github.com/worker-pg-org/discovered-svc.git",
                token_env="SHOULD_BE_IGNORED",
                webhook_secret_env="GITHUB_WEBHOOK_SECRET",
                default_index_enabled=True,
                credential_profile_id=cred_id,
            )
            assert res_reg.outcome == "registered"
            assert res_reg.repo.credential_profile_id == cred_id
            assert res_reg.repo.token_env is None

            # Re-sync with inline PAT must preserve the repo's credential_profile_id override
            res_keep = await repo_store.upsert_discovered_repo(
                source_id=src_id,
                forge="github",
                slug="worker-pg-org/discovered-svc",
                default_branch="main",
                clone_url="https://github.com/worker-pg-org/discovered-svc.git",
                token_env="OTHER_PAT",
                webhook_secret_env="GITHUB_WEBHOOK_SECRET",
                default_index_enabled=True,
                credential_profile_id=None,
            )
            assert res_keep.outcome == "unchanged"
            assert res_keep.repo.credential_profile_id == cred_id
            assert res_keep.repo.token_env is None

            # Clean up rows created by this test so sibling live tests stay clean
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM repos WHERE id = :rid"), {"rid": res_reg.repo.id})
                await conn.execute(text("DELETE FROM discovery_sources WHERE id = :sid"), {"sid": src_id})
                await conn.execute(text("DELETE FROM forge_credentials WHERE id = :cid"), {"cid": cred_id})
        finally:
            await engine.dispose()

    asyncio.run(_exercise())
