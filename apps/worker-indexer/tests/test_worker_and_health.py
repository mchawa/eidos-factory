"""Tests for IndexerWorker concurrency/fencing/retries, :8083 health/metrics app, config, CLI, and Dockerfile."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from factory_core.db.types import (
    RepoRecord,
    ServerSettingsRecord,
    SnapshotCreate,
)
from factory_core.observability import CONTENT_TYPE_PROMETHEUS, MetricsRegistry
from factory_core.storage import FilesystemSnapshotStore, StorageError
from worker_indexer.api.health import HealthResponse, IndexerMetrics, ReadyResponse, build_indexer_health_app
from worker_indexer.config.settings import IndexerWorkerConfig, load_worker_config_from_env
from worker_indexer.services.builder import (
    ORPHAN_GC_LEADER_LOCK_KEY,
    BuildArtifacts,
    IncrementalSnapshotBuilder,
    OrphanGarbageCollector,
    SnapshotBuildError,
)
from worker_indexer.services.mirror_cache import MirrorCache
from worker_indexer.services.worker import (
    IndexerWorker,
    build_worker_runtime,
    serve_worker_indexer,
)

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


def _dummy_artifacts(tmp_path: Path, repo_id: int, commit_sha: str, *, is_default_head: bool = True) -> BuildArtifacts:
    zst = tmp_path / f"{repo_id}-{commit_sha[:8]}.zst"
    gz = tmp_path / f"{repo_id}-{commit_sha[:8]}.gz"
    zst.write_bytes(b"zstd-bytes")
    gz.write_bytes(b"gzip-bytes")
    snap = SnapshotCreate(
        repo_id=repo_id,
        commit_sha=commit_sha,
        branch="main",
        schema_version="2.0",
        embedding_schema_version="",
        uncompressed_sha256="a" * 64,
        uncompressed_bytes=128,
        zstd_object_key=f"snapshots/repo-{repo_id}/{commit_sha}/2.0_none/aaaaaaaaaaaaaaaa/index.db.zst",
        zstd_sha256="b" * 64,
        zstd_bytes=10,
        gzip_object_key=f"snapshots/repo-{repo_id}/{commit_sha}/2.0_none/aaaaaaaaaaaaaaaa/index.db.gz",
        gzip_sha256="c" * 64,
        gzip_bytes=10,
    )
    return BuildArtifacts(
        snapshot=snap,
        zstd_path=zst,
        gzip_path=gz,
        is_default_head=is_default_head,
        seeded_from_snapshot_id=None,
        seed_outcome="miss",
        embedding_warning=None,
    )


def test_worker_fencing_before_upload_mid_build_and_at_commit(tmp_path: Path) -> None:
    """Verify worker aborts cleanly without uploading or overwriting when lease is lost at any stage."""

    async def _run() -> None:
        state_store = _new_fake_store()
        snapshot_store = FilesystemSnapshotStore(tmp_path / "bucket")
        mirror_cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        repo = await state_store.create_repo(forge="github", slug="acme/fence-repo")

        # Case 1: Job cancelled BEFORE upload fence runs -> ZERO objects uploaded to SnapshotStore!
        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
        )
        job1 = await state_store.enqueue_job(repo.id, trigger_source="admin")

        async def _build_and_cancel(
            repo: RepoRecord,
            *,
            export_dir: Path,
            requested_sha: str | None = None,
            branch: str | None = None,
            settings: ServerSettingsRecord | None = None,
            job_id: int | None = None,
        ) -> BuildArtifacts:
            del requested_sha, branch, settings, job_id
            await state_store.cancel_job(job1.id, reason="admin cancelled before upload")
            return _dummy_artifacts(export_dir, repo.id, "1" * 40)

        builder.build_artifacts = _build_and_cancel
        metrics = IndexerMetrics()
        worker = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            metrics=metrics,
            worker_id="w-fence-1",
            lease_seconds=300,
        )
        outcome1 = await worker.claim_and_process_one()
        assert outcome1 is not None and outcome1.status == "lease_lost"
        assert await snapshot_store.list_objects("snapshots/") == []
        assert await state_store.get_latest_snapshot(repo.id) is None

        # Case 2: Background heartbeat detects cancellation mid-build and cancels active build task!
        job2 = await state_store.enqueue_job(repo.id, trigger_source="admin")
        build_started = asyncio.Event()

        async def _slow_build(
            repo: RepoRecord,
            *,
            export_dir: Path,
            requested_sha: str | None = None,
            branch: str | None = None,
            settings: ServerSettingsRecord | None = None,
            job_id: int | None = None,
        ) -> BuildArtifacts:
            del repo, export_dir, requested_sha, branch, settings, job_id
            build_started.set()
            await asyncio.sleep(5.0)
            raise AssertionError("should have been cancelled by heartbeat")

        builder.build_artifacts = _slow_build
        worker2 = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            metrics=metrics,
            worker_id="w-fence-2",
            lease_seconds=300,
            heartbeat_interval_seconds=0.05,
        )
        claimed2 = await state_store.claim_next_job("w-fence-2", lease_seconds=300)
        assert claimed2 is not None and claimed2.id == job2.id
        run_task = asyncio.create_task(worker2.process_job(claimed2))
        await asyncio.wait_for(build_started.wait(), timeout=2.0)
        await state_store.cancel_job(job2.id, reason="cancelled mid-build")
        outcome2 = await asyncio.wait_for(run_task, timeout=2.0)
        assert outcome2.status == "lease_lost"

        # Case 3: Lease fenced right at atomic commit (after upload) -> commit returns None -> lease_lost!
        job3 = await state_store.enqueue_job(repo.id, trigger_source="admin")

        async def _fast_build(
            repo: RepoRecord,
            *,
            export_dir: Path,
            requested_sha: str | None = None,
            branch: str | None = None,
            settings: ServerSettingsRecord | None = None,
            job_id: int | None = None,
        ) -> BuildArtifacts:
            del requested_sha, branch, settings, job_id
            return _dummy_artifacts(export_dir, repo.id, "2" * 40)

        builder.build_artifacts = _fast_build
        orig_upload = builder.upload_artifacts

        async def _upload_then_cancel(artifacts: BuildArtifacts) -> None:
            await orig_upload(artifacts)
            await state_store.cancel_job(job3.id, reason="cancelled right before commit")

        builder.upload_artifacts = _upload_then_cancel
        outcome3 = await worker.claim_and_process_one()
        assert outcome3 is not None and outcome3.status == "lease_lost"
        assert await state_store.get_latest_snapshot(repo.id) is None

    asyncio.run(_run())


def test_worker_retries_exponential_backoff_reclaim_and_concurrency(tmp_path: Path) -> None:
    """Verify retry backoff to failed, expired lease reclaim, and multi-slot concurrency daemon lifecycle."""

    async def _run() -> None:
        now_holder = [datetime(2026, 12, 30, 15, 0, 0, tzinfo=UTC)]
        state_store = _new_fake_store(clock=lambda: now_holder[0])
        snapshot_store = FilesystemSnapshotStore(tmp_path / "bucket")
        mirror_cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        r1 = await state_store.create_repo(forge="github", slug="acme/retry-repo")
        r2 = await state_store.create_repo(forge="github", slug="acme/concurrent-repo")

        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
        )

        async def _always_fail(
            repo: RepoRecord,
            *,
            export_dir: Path,
            requested_sha: str | None = None,
            branch: str | None = None,
            settings: ServerSettingsRecord | None = None,
            job_id: int | None = None,
        ) -> BuildArtifacts:
            del repo, export_dir, requested_sha, branch, settings, job_id
            raise SnapshotBuildError("transient git failure")

        builder.build_artifacts = _always_fail
        metrics = IndexerMetrics()
        gc = OrphanGarbageCollector(state_store=state_store, snapshot_store=snapshot_store, lease_seconds=300)
        worker = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            orphan_gc=gc,
            metrics=metrics,
            worker_id="w-retry",
            lease_seconds=300,
            base_retry_backoff_seconds=30,
            max_retry_backoff_seconds=300,
        )

        job = await state_store.enqueue_job(r1.id, max_attempts=2, trigger_source="admin")
        out1 = await worker.claim_and_process_one()
        assert out1 is not None and out1.status == "retried"
        after1 = await state_store.get_job(job.id)
        assert after1 is not None and after1.status == "queued"
        assert (after1.run_after - now_holder[0]).total_seconds() == 30.0

        # Advance past backoff -> 2nd attempt hits max_attempts=2 -> permanently failed
        now_holder[0] += timedelta(seconds=31)
        out2 = await worker.claim_and_process_one()
        assert out2 is not None and out2.status == "failed"
        after2 = await state_store.get_job(job.id)
        assert after2 is not None and after2.status == "failed"

        # Expired lease reclaim
        job_exp = await state_store.enqueue_job(r2.id, max_attempts=3, trigger_source="poll")
        claimed = await state_store.claim_next_job("dead-worker", lease_seconds=60)
        assert claimed is not None and claimed.id == job_exp.id
        now_holder[0] += timedelta(seconds=61)
        reclaimed = await worker.run_reclaim_once()
        assert reclaimed == 1
        assert await worker.run_orphan_gc_once() == 0

        # Concurrent daemon slots + clean stop()
        active_builds = 0
        max_parallel = 0

        async def _parallel_build(
            repo: RepoRecord,
            *,
            export_dir: Path,
            requested_sha: str | None = None,
            branch: str | None = None,
            settings: ServerSettingsRecord | None = None,
            job_id: int | None = None,
        ) -> BuildArtifacts:
            nonlocal active_builds, max_parallel
            del requested_sha, branch, settings, job_id
            active_builds += 1
            max_parallel = max(max_parallel, active_builds)
            try:
                await asyncio.sleep(0.06)
                return _dummy_artifacts(export_dir, repo.id, f"{repo.id:040x}")
            finally:
                active_builds -= 1

        builder.build_artifacts = _parallel_build
        now_holder[0] += timedelta(seconds=120)
        await state_store.enqueue_job(r1.id, trigger_source="admin")

        daemon = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            orphan_gc=gc,
            metrics=metrics,
            worker_id="w-daemon",
            max_concurrency=2,
            claim_poll_seconds=0.02,
            reclaim_interval_seconds=0.1,
            orphan_gc_interval_seconds=1,
            poller_enabled=False,
        )
        daemon.start()
        try:
            deadline = asyncio.get_running_loop().time() + 3.0
            while asyncio.get_running_loop().time() < deadline:
                s1 = await state_store.get_latest_snapshot(r1.id)
                s2 = await state_store.get_latest_snapshot(r2.id)
                if s1 is not None and s2 is not None:
                    break
                await asyncio.sleep(0.02)
            assert await state_store.get_latest_snapshot(r1.id) is not None
            assert await state_store.get_latest_snapshot(r2.id) is not None
            assert max_parallel == 2
        finally:
            await daemon.stop()

    asyncio.run(_run())


def test_health_readyz_metrics_and_runtime_lifespan(tmp_path: Path) -> None:
    """Verify :8083 /healthz, /readyz degradation, Prometheus /metrics exposition, and runtime lifespan."""
    state_store = _new_fake_store()
    snapshot_store = FilesystemSnapshotStore(tmp_path / "bucket")
    metrics = IndexerMetrics()
    metrics.jobs_claimed.inc(3)
    metrics.jobs_completed.inc(2, outcome="succeeded")
    metrics.build_duration.observe(1.5)
    metrics.incremental_seed.inc(1, outcome="hit")
    metrics.poller_checks.inc(4, outcome="unchanged")
    metrics.orphan_gc_deleted.inc(2)

    app = build_indexer_health_app(
        state_store=state_store,
        snapshot_store=snapshot_store,
        metrics=metrics,
        worker_id="worker-health-1",
    )
    assert isinstance(app, FastAPI)

    with TestClient(app) as client:
        r_health = client.get("/healthz")
        assert r_health.status_code == 200
        parsed_health = HealthResponse.model_validate(r_health.json())
        assert parsed_health.status == "ok"
        assert parsed_health.worker_id == "worker-health-1"

        r_ready = client.get("/readyz")
        assert r_ready.status_code == 200
        parsed_ready = ReadyResponse.model_validate(r_ready.json())
        assert parsed_ready.status == "ready"
        assert r_ready.json() == {
            "status": "ready",
            "service": "eidos-factory-worker-indexer",
            "worker_id": "worker-health-1",
            "db_ok": True,
            "storage_ok": True,
        }

        # DB failure degrades /readyz to 503 while /healthz stays 200!
        state_store.set_healthy(False)
        assert client.get("/healthz").status_code == 200
        r_deg = client.get("/readyz")
        assert r_deg.status_code == 503
        assert r_deg.json()["db_ok"] is False
        assert r_deg.json()["storage_ok"] is True

        # Exception in storage check degrades /readyz gracefully to 503
        state_store.set_healthy(True)
        orig_check = snapshot_store.check_health

        async def _boom() -> bool:
            raise RuntimeError("s3 unreachable")

        snapshot_store.check_health = _boom  # type: ignore[method-assign]
        r_s3 = client.get("/readyz")
        assert r_s3.status_code == 503
        assert r_s3.json()["storage_ok"] is False
        snapshot_store.check_health = orig_check  # type: ignore[method-assign]

        # DB exception degrades /readyz gracefully to 503 while /healthz stays 200
        orig_db_check = state_store.check_health

        async def _db_boom() -> bool:
            raise RuntimeError("pg gone")

        state_store.check_health = _db_boom  # type: ignore[method-assign]
        r_db_exc = client.get("/readyz")
        assert r_db_exc.status_code == 503
        assert r_db_exc.json()["db_ok"] is False
        state_store.check_health = orig_db_check  # type: ignore[method-assign]

        # Prometheus metrics exposition
        metrics.jobs_queued.set(4)
        metrics.oldest_queued_job_age_seconds.set(42.5)
        metrics.repos_stale_total.set(2)
        r_metrics = client.get("/metrics")
        assert r_metrics.status_code == 200
        assert r_metrics.headers["content-type"].startswith(CONTENT_TYPE_PROMETHEUS.split(";")[0])
        body = r_metrics.text
        assert "indexer_jobs_claimed_total 3" in body
        assert 'indexer_jobs_completed_total{outcome="succeeded"} 2' in body
        assert "indexer_build_duration_seconds_count 1" in body
        assert 'indexer_incremental_seed_total{outcome="hit"} 1' in body
        assert 'indexer_poller_checks_total{outcome="unchanged"} 4' in body
        assert 'indexer_poller_checks_total{outcome="failed"} 0' in body
        assert 'indexer_discovery_sources_synced_total{forge="github",outcome="rate_limited"} 0' in body
        assert 'indexer_discovery_sources_synced_total{forge="github",outcome="webhook_error"} 0' in body
        assert 'indexer_discovery_sources_synced_total{forge="gitlab",outcome="rate_limited"} 0' in body
        assert 'indexer_discovery_sources_synced_total{forge="gitlab",outcome="webhook_error"} 0' in body
        assert "indexer_orphan_gc_deleted_total 2" in body
        assert "indexer_jobs_queued 4" in body
        assert "indexer_oldest_queued_job_age_seconds 42.5" in body
        assert "indexer_repos_stale_total 2" in body

    # Raw MetricsRegistry and metrics=None variants also work cleanly
    for alt_metrics in (MetricsRegistry(), None):
        alt_app = build_indexer_health_app(
            state_store=state_store,
            snapshot_store=snapshot_store,
            metrics=alt_metrics,
        )
        with TestClient(alt_app) as alt_client:
            assert alt_client.get("/metrics").status_code == 200

    # build_worker_runtime lifespan starts and stops background tasks cleanly and refreshes gauges
    cfg = load_worker_config_from_env(
        {
            "INDEXER_WORK_DIR": str(tmp_path / "rt-work"),
            "INDEXER_MAX_CONCURRENCY": "1",
            "INDEXER_POLLER_ENABLED": "true",
            "INDEXER_ORPHAN_GC_INTERVAL_SECONDS": "1",
        }
    )
    rt_store = _new_fake_store(clock=lambda: datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC))

    async def _seed_and_refresh() -> None:
        r_stale = await rt_store.create_repo(forge="github", slug="acme/stale", default_branch="main")
        r_ok = await rt_store.create_repo(forge="github", slug="acme/ok", default_branch="main")
        r_webhook = await rt_store.create_repo(
            forge="github", slug="acme/webhook", default_branch="main", poll_interval_seconds=0
        )
        r_glob = await rt_store.create_repo(
            forge="github",
            slug="acme/glob-empty",
            default_branch="main",
            tracked_branches=["release/*"],
        )
        # r_stale has poll failure; r_webhook has overdue next_poll_at + failure but poll_interval_seconds=0 (ignored);
        # r_glob polled cleanly with empty branch_heads and no last_remote_sha (ignored);
        # r_ok has not been polled yet (healthy).
        await rt_store.record_repo_poll_result(
            r_stale.id,
            next_poll_at=datetime(2027, 1, 1, 12, 10, 0, tzinfo=UTC),
            failed=True,
            polled_at=datetime(2027, 1, 1, 11, 59, 0, tzinfo=UTC),
        )
        await rt_store.record_repo_poll_result(
            r_webhook.id,
            next_poll_at=datetime(2027, 1, 1, 11, 0, 0, tzinfo=UTC),
            failed=True,
            polled_at=datetime(2027, 1, 1, 10, 50, 0, tzinfo=UTC),
        )
        await rt_store.record_repo_poll_result(
            r_glob.id,
            next_poll_at=datetime(2027, 1, 1, 12, 10, 0, tzinfo=UTC),
            branch_heads={},
            clear_last_remote_sha=True,
            failed=False,
            polled_at=datetime(2027, 1, 1, 11, 59, 0, tzinfo=UTC),
        )
        await rt_store.enqueue_job(
            r_webhook.id,
            branch="main",
            trigger_source="webhook",
            run_after=datetime(2027, 1, 1, 11, 58, 0, tzinfo=UTC),
        )
        await rt_store.enqueue_job(
            r_ok.id,
            branch="main",
            trigger_source="poll",
            run_after=datetime(2027, 1, 1, 12, 30, 0, tzinfo=UTC),
        )

    asyncio.run(_seed_and_refresh())
    worker, rt_app = build_worker_runtime(
        state_store=rt_store,
        snapshot_store=snapshot_store,
        config=cfg,
    )

    async def _check_refresh() -> None:
        snap = await worker.refresh_queue_metrics_once()
        assert snap is not None
        assert snap.jobs_queued == 2
        assert snap.oldest_queued_job_age_seconds == 120.0
        assert snap.repos_stale == 1

        # Verify all 4 false-positive configurations report repos_stale == 0.
        fp_store = _new_fake_store(clock=lambda: datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC))
        await fp_store.update_server_settings(default_poll_interval_seconds=0)
        r_global_off = await fp_store.create_repo(forge="github", slug="acme/global-off", default_branch="main")
        await fp_store.record_repo_poll_result(
            r_global_off.id,
            next_poll_at=datetime(2027, 1, 1, 10, 0, 0, tzinfo=UTC),
            failed=True,
            polled_at=datetime(2027, 1, 1, 9, 55, 0, tzinfo=UTC),
        )
        r_repo_off = await fp_store.create_repo(
            forge="github", slug="acme/repo-off", default_branch="main", poll_interval_seconds=0
        )
        await fp_store.record_repo_poll_result(
            r_repo_off.id,
            next_poll_at=datetime(2027, 1, 1, 10, 0, 0, tzinfo=UTC),
            failed=True,
            polled_at=datetime(2027, 1, 1, 9, 55, 0, tzinfo=UTC),
        )
        r_glob_only = await fp_store.create_repo(
            forge="github", slug="acme/glob-only", default_branch="main", tracked_branches=["release/*"]
        )
        await fp_store.record_repo_poll_result(
            r_glob_only.id,
            next_poll_at=datetime(2027, 1, 1, 12, 10, 0, tzinfo=UTC),
            branch_heads={},
            clear_last_remote_sha=True,
            failed=False,
            polled_at=datetime(2027, 1, 1, 11, 59, 0, tzinfo=UTC),
        )
        r_poller_off = await fp_store.create_repo(
            forge="github", slug="acme/poller-off", default_branch="main", poll_interval_seconds=300
        )
        await fp_store.record_repo_poll_result(
            r_poller_off.id,
            next_poll_at=datetime(2027, 1, 1, 10, 0, 0, tzinfo=UTC),
            branch_heads={},
            clear_last_remote_sha=True,
            failed=False,
            polled_at=datetime(2027, 1, 1, 9, 55, 0, tzinfo=UTC),
        )
        fp_snap = await fp_store.get_queue_health_metrics(
            now=datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC),
            overdue_grace_seconds=300,
            poller_enabled=False,
        )
        assert fp_snap.repos_stale == 0

        orig_fn = rt_store.get_queue_health_metrics

        async def _fail_metrics(**_kwargs: Any) -> Any:
            raise RuntimeError("transient db error")

        rt_store.get_queue_health_metrics = _fail_metrics  # type: ignore[method-assign]
        assert await worker.refresh_queue_metrics_once() is None
        rt_store.get_queue_health_metrics = orig_fn  # type: ignore[method-assign]

    asyncio.run(_check_refresh())
    scrape_only_app = build_indexer_health_app(
        state_store=rt_store,
        snapshot_store=snapshot_store,
        metrics=worker.metrics,
    )
    with TestClient(scrape_only_app) as scrape_client:
        rt_metrics = scrape_client.get("/metrics").text
        assert "indexer_jobs_queued 2" in rt_metrics
        assert "indexer_oldest_queued_job_age_seconds 120" in rt_metrics
        assert "indexer_repos_stale_total 1" in rt_metrics

    with TestClient(rt_app) as client:
        assert client.get("/healthz").status_code == 200


def test_worker_edge_cases_disabled_repo_gc_outcomes_and_validation(tmp_path: Path) -> None:
    """Cover disabled/missing repos, pruned-key delete errors, orphan GC outcomes, and bounds validation."""

    async def _run() -> None:
        now = datetime(2026, 12, 30, 16, 0, 0, tzinfo=UTC)
        state_store = _new_fake_store(clock=lambda: now)
        snapshot_store = FilesystemSnapshotStore(tmp_path / "bucket")
        mirror_cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
        )

        # Validation guards
        with pytest.raises(ValueError, match="max_concurrency"):
            IndexerWorker(state_store=state_store, snapshot_store=snapshot_store, builder=builder, max_concurrency=0)
        with pytest.raises(ValueError, match="lease_seconds"):
            IndexerWorker(state_store=state_store, snapshot_store=snapshot_store, builder=builder, lease_seconds=0)

        # L-WORKER-3: disabled & deleted repo jobs transition immediately to terminal 'cancelled' without retrying 3x!
        disabled_repo = await state_store.create_repo(forge="github", slug="acme/off", index_enabled=False)
        j_off = await state_store.enqueue_job(disabled_repo.id, max_attempts=3, trigger_source="admin")
        worker_no_gc = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            worker_id="w-edge",
        )
        assert await worker_no_gc.run_orphan_gc_once() == 0
        out_off = await worker_no_gc.claim_and_process_one()
        assert out_off is not None and out_off.status == "cancelled"
        assert out_off.error is not None and "disabled" in out_off.error
        j_off_after = await state_store.get_job(j_off.id)
        assert j_off_after is not None and j_off_after.status == "cancelled" and j_off_after.attempts == 1

        # Deleted repo also cancels immediately without retrying
        del_repo = await state_store.create_repo(forge="github", slug="acme/gone")
        j_del = await state_store.enqueue_job(del_repo.id, max_attempts=3, trigger_source="admin")
        del state_store._repos[del_repo.id]
        out_del = await worker_no_gc.claim_and_process_one()
        assert out_del is not None and out_del.status == "cancelled"
        assert out_del.error is not None and "no longer exists" in out_del.error
        j_del_after = await state_store.get_job(j_del.id)
        assert j_del_after is not None and j_del_after.status == "cancelled" and j_del_after.attempts == 1

        # Pruned-key delete failure is logged without crashing
        orig_del = snapshot_store.delete_object

        async def _fail_del(key: str) -> bool:
            raise StorageError(f"cannot delete {key}")

        snapshot_store.delete_object = _fail_del  # type: ignore[method-assign]
        await worker_no_gc._delete_pruned_keys(["snapshots/repo-1/abc/index.db.zst"])
        snapshot_store.delete_object = orig_del  # type: ignore[method-assign]

        # Orphan GC outcomes: skipped_not_leader (using dedicated ORPHAN_GC_LEADER_LOCK_KEY), completed, and error
        old_key = "snapshots/repo-77/deadbeef/2.0_none/1111111111111111/index.db.zst"
        await snapshot_store.put_object_bytes(old_key, b"orphan")
        old_ts = (now - timedelta(seconds=4000)).timestamp()
        os.utime(snapshot_store.root_dir / old_key, (old_ts, old_ts))

        gc = OrphanGarbageCollector(
            state_store=state_store,
            snapshot_store=snapshot_store,
            lease_seconds=300,
            clock=lambda: now,
        )
        worker_gc = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            orphan_gc=gc,
            worker_id="w-gc",
        )
        async with state_store.leader_lock(ORPHAN_GC_LEADER_LOCK_KEY):
            assert await worker_gc.run_orphan_gc_once() == 0
        assert await worker_gc.run_orphan_gc_once() == 1

        async def _gc_boom():
            raise RuntimeError("gc failure")

        gc.run_once = _gc_boom  # type: ignore[method-assign]
        assert await worker_gc.run_orphan_gc_once() == 0

    asyncio.run(_run())


def test_config_cli_entrypoint_and_dockerfile(tmp_path: Path) -> None:
    """Verify env config parsing/clamping, serve_worker_indexer wiring, python -m CLI, and Dockerfile posture."""
    cfg = load_worker_config_from_env(
        {
            "INDEXER_WORK_DIR": str(tmp_path / "w"),
            "INDEXER_MAX_CONCURRENCY": "4",
            "INDEXER_MAX_MIRROR_DISK_MB": "2048",
            "INDEXER_LEASE_SECONDS": "2400",
            "INDEXER_ORPHAN_MIN_AGE_SECONDS": "60",
            "INDEXER_POLLER_ENABLED": "false",
            "INDEXER_POLL_CONCURRENCY": "12",
            "INDEXER_MAX_MATCHED_BRANCHES_PER_REPO": "75",
            "ALLOWED_SECRET_ENVS": "GITHUB_TOKEN, GITLAB_TOKEN",
            "EMBED_SERVICE_URL": "http://svc-embed:8082",
            "EMBED_INTERNAL_TOKEN": "tok-abc",
        }
    )
    assert cfg.max_concurrency == 4
    assert cfg.max_mirror_disk_mb == 2048
    # Clamped to max(60, 3600, 2 * 2400) = 4800
    assert cfg.orphan_min_age_seconds == 4800
    assert cfg.poller_enabled is False
    assert cfg.poll_concurrency == 12
    assert cfg.max_matched_branches_per_repo == 75
    assert cfg.allowed_secret_envs == frozenset({"GITHUB_TOKEN", "GITLAB_TOKEN"})

    with pytest.raises(ValueError, match="INDEXER_MAX_CONCURRENCY"):
        load_worker_config_from_env({"INDEXER_MAX_CONCURRENCY": "0"})
    with pytest.raises(ValueError, match="INDEXER_MAX_MATCHED_BRANCHES_PER_REPO"):
        load_worker_config_from_env({"INDEXER_MAX_MATCHED_BRANCHES_PER_REPO": "0"})
    with pytest.raises(ValueError, match="INDEXER_MAX_MATCHED_BRANCHES_PER_REPO"):
        load_worker_config_from_env({"INDEXER_MAX_MATCHED_BRANCHES_PER_REPO": "501"})
    with pytest.raises(ValueError, match="INDEXER_MAX_CONCURRENCY"):
        load_worker_config_from_env({"INDEXER_MAX_CONCURRENCY": "abc"})
    with pytest.raises(ValueError, match="INDEXER_CLAIM_POLL_SECONDS"):
        load_worker_config_from_env({"INDEXER_CLAIM_POLL_SECONDS": "not-a-float"})
    with pytest.raises(ValueError, match="INDEXER_CLAIM_POLL_SECONDS"):
        load_worker_config_from_env({"INDEXER_CLAIM_POLL_SECONDS": "0.001"})
    for non_finite in ("nan", "inf", "-inf"):
        with pytest.raises(ValueError, match="finite"):
            load_worker_config_from_env({"INDEXER_POLL_TICK_SECONDS": non_finite})
    with pytest.raises(ValidationError):
        IndexerWorkerConfig(worker_id="w-bad", work_dir=tmp_path, poll_tick_seconds=float("inf"))
    with pytest.raises(ValidationError):
        IndexerWorkerConfig(worker_id="w-bad", work_dir=tmp_path, claim_poll_seconds=float("nan"))

    # Importing __main__ and exercising main([...]) verifies stdlib argparse entrypoint
    import worker_indexer.__main__ as main_mod

    with patch("worker_indexer.__main__.serve_worker_indexer") as mock_serve:
        assert main_mod.main(["--host", "0.0.0.0", "--port", "9093"]) == 0
        mock_serve.assert_called_once_with(host="0.0.0.0", port=9093)

    # serve_worker_indexer fails fast without DATABASE_URL
    with patch.dict(os.environ, {"DATABASE_URL": ""}, clear=False), pytest.raises(RuntimeError, match="DATABASE_URL"):
        serve_worker_indexer(host="127.0.0.1", port=8083)

    # serve_worker_indexer invokes uvicorn.run when DATABASE_URL is configured
    with (
        patch.dict(
            os.environ,
            {
                "DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/eidos",
                "STORAGE_BACKEND": "filesystem",
                "SNAPSHOT_LOCAL_DIR": str(tmp_path / "snaps"),
                "INDEXER_WORK_DIR": str(tmp_path / "w2"),
            },
            clear=False,
        ),
        patch("worker_indexer.services.worker.uvicorn.run") as mock_uvicorn,
    ):
        serve_worker_indexer(host="0.0.0.0", port=8083)
        assert mock_uvicorn.call_count == 1
        assert mock_uvicorn.call_args.kwargs["host"] == "0.0.0.0"
        assert mock_uvicorn.call_args.kwargs["port"] == 8083

    # python -m worker_indexer --help invokes stdlib argparse CLI cleanly
    proc = subprocess.run(
        [sys.executable, "-m", "worker_indexer", "--help"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0
    assert "--host" in proc.stdout
    assert "--port" in proc.stdout

    # Dockerfile guardrails (C1: /app and /opt/eidos owned root:root 0755/0644; only /home/factory & /work chowned 1000:1000)
    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile"
    content = dockerfile.read_text(encoding="utf-8")
    assert "FROM python:3.14-slim-bookworm" in content
    assert "ARG UV_VERSION=0.13.13" in content
    assert "git ca-certificates" in content
    assert 'uv tool install "eidos-ai==1.4.0"' in content
    assert "[semantic]" not in content
    assert "chown -R root:root /app /opt/eidos" in content
    assert "chmod -R a+rX,go-w /app /opt/eidos" in content
    assert "chown -R 1000:1000 /home/factory /work" in content
    assert "chown -R 1000:1000 /app" not in content
    assert content.index("USER 1000:1000") < content.index("CMD ")
    assert 'UV_TOOL_DIR="/opt/eidos/uv-tools"' in content
    assert 'UV_TOOL_BIN_DIR="/opt/eidos/bin"' in content
    assert "COPY apps/worker-indexer/alembic apps/worker-indexer/alembic" in content
    assert "COPY apps/worker-indexer/scripts/migrate.sh apps/worker-indexer/scripts/migrate.sh" in content
    assert "makemigrations.sh" not in content
    assert "EXPOSE 8083" in content
    assert 'CMD ["python", "-m", "worker_indexer", "--host", "0.0.0.0", "--port", "8083"]' in content

    # Per-service config/.env.example documents canonical env vars safely
    env_example = Path(__file__).resolve().parents[1] / "config" / ".env.example"
    assert env_example.is_file()
    env_text = env_example.read_text(encoding="utf-8")
    for required_var in (
        "DATABASE_URL=",
        "STORAGE_BACKEND=",
        "S3_ENDPOINT_URL=",
        "S3_FORCE_PATH_STYLE=true",
        "EMBED_SERVICE_URL=",
        "EMBED_INTERNAL_TOKEN=",
        "ALLOWED_SECRET_ENVS=",
        "INDEXER_WORK_DIR=",
        "INDEXER_MAX_CONCURRENCY=",
        "INDEXER_MAX_MIRROR_DISK_MB=",
        "INDEXER_LEASE_SECONDS=",
        "INDEXER_ORPHAN_GC_INTERVAL_SECONDS=",
        "INDEXER_ORPHAN_MIN_AGE_SECONDS=",
        "INDEXER_POLLER_ENABLED=",
        "INDEXER_POLL_CONCURRENCY=",
        "INDEXER_MAX_MATCHED_BRANCHES_PER_REPO=",
    ):
        assert required_var in env_text


def test_worker_post_commit_pruning_holds_repo_lock_and_uses_published_branch(tmp_path: Path) -> None:
    """Post-commit pruning acquires repo_lock(repo.id) across prune_old_snapshots + S3 delete to block concurrent claims."""
    from dataclasses import replace

    async def _run() -> None:
        state_store = _new_fake_store()
        snapshot_store = FilesystemSnapshotStore(tmp_path / "bucket")
        mirror_cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        repo = await state_store.create_repo(
            forge="github",
            slug="acme/lock-prune",
            default_branch="main",
            tracked_branches=["main", "release/*"],
            max_snapshots=1,
        )
        # Seed an older snapshot on release/2.x so completing a new release/2.x job triggers S3 delete
        old_snap = _dummy_artifacts(tmp_path, repo.id, "0" * 40).snapshot
        old_snap = replace(old_snap, branch="release/2.x")
        await snapshot_store.put_object_bytes(old_snap.zstd_object_key, b"old-zst")
        await snapshot_store.put_object_bytes(old_snap.gzip_object_key, b"old-gz")
        await state_store.commit_snapshot(old_snap, update_latest=True)

        await state_store.enqueue_job(repo.id, branch="release/2.x", trigger_source="admin", priority=10)
        await state_store.enqueue_job(repo.id, branch="main", trigger_source="admin", priority=20)

        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
        )

        async def _build_release(
            repo: RepoRecord,
            *,
            export_dir: Path,
            requested_sha: str | None = None,
            branch: str | None = None,
            settings: ServerSettingsRecord | None = None,
            job_id: int | None = None,
        ) -> BuildArtifacts:
            del requested_sha, settings, job_id
            art = _dummy_artifacts(export_dir, repo.id, "1" * 40)
            return replace(
                art,
                snapshot=replace(art.snapshot, branch=branch or "main"),
                is_default_head=False,
                is_branch_head=True,
            )

        builder.build_artifacts = _build_release

        # Intercept snapshot_store.delete_object to prove repo_lock blocks a concurrent claim_next_job for the SAME repo
        # when immediate_storage_delete=True, while default mode defers S3 deletion to OrphanGarbageCollector (M11)!
        claim_during_delete: list[Any] = []
        orig_delete = snapshot_store.delete_object

        async def _spy_delete(key: str) -> bool:
            claim_during_delete.append(await state_store.claim_next_job("concurrent-worker", lease_seconds=60))
            return await orig_delete(key)

        snapshot_store.delete_object = _spy_delete  # type: ignore[method-assign]

        worker = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            worker_id="w-lock-prune",
            immediate_storage_delete=True,
        )
        outcome = await worker.claim_and_process_one()
        assert outcome is not None and outcome.status == "succeeded"
        assert len(claim_during_delete) == 2
        assert all(c is None for c in claim_during_delete)
        # Once repo_lock is released, the queued 'main' job is immediately claimable!
        next_claimed = await state_store.claim_next_job("concurrent-worker", lease_seconds=60)
        assert next_claimed is not None and next_claimed.branch == "main"

    asyncio.run(_run())


def test_worker_sigterm_grace_drain_lease_release_and_m15_post_commit_resilience(tmp_path: Path) -> None:
    """Verify H13/M38 (SIGTERM stops new claims, grace drain window, cancelled active-job lease release in DB,
    and enter_task drain before mirror_cache.close) and M15 (heartbeat stops before post-commit pruning, and
    post-commit pruning failure never flips a committed succeeded job to failed/retried).
    """

    async def _run() -> None:
        state_store = _new_fake_store()
        snapshot_store = FilesystemSnapshotStore(tmp_path / "bucket")
        mirror_cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        r1 = await state_store.create_repo(forge="github", slug="acme/sigterm-repo")
        r2 = await state_store.create_repo(forge="github", slug="acme/m15-repo")

        # 1. H13/M38: Active job cancelled after grace window releases lease immediately back to queued!
        j1 = await state_store.enqueue_job(r1.id, trigger_source="admin", max_attempts=3)
        j_queued = await state_store.enqueue_job(r2.id, trigger_source="admin", max_attempts=3)
        build_started = asyncio.Event()

        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
        )

        async def _blocking_build(
            repo: RepoRecord,
            *,
            export_dir: Path,
            requested_sha: str | None = None,
            branch: str | None = None,
            settings: ServerSettingsRecord | None = None,
            job_id: int | None = None,
        ) -> BuildArtifacts:
            del repo, export_dir, requested_sha, branch, settings, job_id
            build_started.set()
            await asyncio.sleep(30.0)
            raise AssertionError("should have been cancelled by stop()")

        builder.build_artifacts = _blocking_build
        daemon = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            worker_id="w-sigterm",
            max_concurrency=1,
            claim_poll_seconds=0.02,
            poller_enabled=False,
            discovery_enabled=False,
            shutdown_grace_seconds=0.05,
        )
        daemon.start()
        await asyncio.wait_for(build_started.wait(), timeout=2.0)

        # Graceful stop stops claiming new jobs, waits 0.05s grace, cancels active job, and releases DB lease!
        await daemon.stop()
        j1_after = await state_store.get_job(j1.id)
        j2_after = await state_store.get_job(j_queued.id)
        assert j1_after is not None
        assert j1_after.status == "queued"
        assert j1_after.worker_id is None
        assert j1_after.lease_expires_at is None
        assert j1_after.attempts == 0  # Rolling restart did not burn a retry attempt!
        assert j2_after is not None and j2_after.status == "queued"

        # 2. H13: Graceful drain window allows a fast in-flight job to complete without cancellation!
        fast_started = asyncio.Event()

        async def _quick_build(
            repo: RepoRecord,
            *,
            export_dir: Path,
            requested_sha: str | None = None,
            branch: str | None = None,
            settings: ServerSettingsRecord | None = None,
            job_id: int | None = None,
        ) -> BuildArtifacts:
            del requested_sha, branch, settings, job_id
            fast_started.set()
            await asyncio.sleep(0.05)
            return _dummy_artifacts(export_dir, repo.id, "3" * 40)

        builder.build_artifacts = _quick_build
        daemon_drain = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            worker_id="w-drain",
            max_concurrency=1,
            claim_poll_seconds=0.02,
            poller_enabled=False,
            discovery_enabled=False,
            shutdown_grace_seconds=2.0,
        )
        daemon_drain.start()
        await asyncio.wait_for(fast_started.wait(), timeout=2.0)
        await daemon_drain.stop()
        j1_drained = await state_store.get_job(j1.id)
        assert j1_drained is not None and j1_drained.status == "succeeded"

        # 3. M15: Heartbeat stops BEFORE post-commit pruning, and post-commit prune error NEVER fails committed job!
        heartbeats_during_prune = 0
        in_prune = False
        orig_hb = state_store.heartbeat_job

        async def _spy_hb(job_id: int, worker_id: str, attempts: int, *, lease_seconds: int = 300) -> bool:
            nonlocal heartbeats_during_prune
            if in_prune:
                heartbeats_during_prune += 1
            return await orig_hb(job_id, worker_id, attempts, lease_seconds=lease_seconds)

        async def _failing_prune(repo_id: int, *, max_snapshots: int, branch: str | None = None) -> list[str]:
            nonlocal in_prune
            del repo_id, max_snapshots, branch
            in_prune = True
            try:
                await asyncio.sleep(0.06)
                raise RuntimeError("transient prune DB glitch")
            finally:
                in_prune = False

        state_store.heartbeat_job = _spy_hb  # type: ignore[method-assign]
        state_store.prune_old_snapshots = _failing_prune  # type: ignore[method-assign]
        m15_worker = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            worker_id="w-m15",
            heartbeat_interval_seconds=0.02,
        )
        out_m15 = await m15_worker.claim_and_process_one()
        assert out_m15 is not None and out_m15.status == "succeeded" and out_m15.snapshot is not None
        assert heartbeats_during_prune == 0
        j2_done = await state_store.get_job(j_queued.id)
        assert j2_done is not None and j2_done.status == "succeeded"

    asyncio.run(_run())
