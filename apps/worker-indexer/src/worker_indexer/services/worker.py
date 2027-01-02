"""Durable PostgreSQL FOR UPDATE SKIP LOCKED worker daemon, lease fencing, and CLI server entrypoint."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import time
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass
from typing import Literal

import uvicorn
from fastapi import FastAPI

from factory_core.db.engine import create_async_db_engine
from factory_core.db.types import IndexJobRecord, SnapshotCreate, SnapshotRecord
from factory_core.observability import configure_json_logging
from factory_core.security import redact_secrets
from factory_core.storage import SnapshotStore, create_snapshot_store_from_env
from worker_indexer.api.health import IndexerMetrics, build_indexer_health_app
from worker_indexer.config.settings import (
    DEFAULT_BASE_RETRY_BACKOFF_SECONDS,
    DEFAULT_CLAIM_POLL_SECONDS,
    DEFAULT_DISCOVERY_TICK_SECONDS,
    DEFAULT_INDEXER_WORK_DIR,
    DEFAULT_LEASE_SECONDS,
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_MAX_RETRY_BACKOFF_SECONDS,
    DEFAULT_ORPHAN_GC_INTERVAL_SECONDS,
    DEFAULT_POLL_TICK_SECONDS,
    DEFAULT_RECLAIM_INTERVAL_SECONDS,
    DEFAULT_SHUTDOWN_GRACE_SECONDS,
    IndexerWorkerConfig,
    default_worker_id,
    load_worker_config_from_env,
)
from worker_indexer.repositories import PostgresWorkerIndexerRepository, QueueHealthMetrics, WorkerIndexerRepository
from worker_indexer.services.builder import (
    ORPHAN_GC_LEADER_LOCK_KEY,
    IncrementalSnapshotBuilder,
    LeaseLostError,
    OrphanGarbageCollector,
    delete_pruned_snapshot_keys,
)
from worker_indexer.services.discovery import DiscoveryRunner
from worker_indexer.services.mirror_cache import MirrorCache
from worker_indexer.services.poller import RepoPoller

_logger = logging.getLogger(__name__)

DEFAULT_LEASE_RELEASE_TIMEOUT_SECONDS = 5.0
JobOutcomeStatus = Literal["succeeded", "retried", "failed", "lease_lost", "cancelled"]


@dataclass(frozen=True, slots=True)
class JobOutcome:
    """Result returned by processing a single claimed index job."""

    job_id: int
    repo_id: int
    status: JobOutcomeStatus
    snapshot: SnapshotRecord | None = None
    pruned_keys: tuple[str, ...] = ()
    error: str | None = None


class IndexerWorker:
    """Horizontally scalable background worker daemon for PostgreSQL index_jobs, polling, discovery, and orphan GC."""

    def __init__(
        self,
        *,
        state_store: WorkerIndexerRepository,
        snapshot_store: SnapshotStore,
        builder: IncrementalSnapshotBuilder,
        poller: RepoPoller | None = None,
        discovery_runner: DiscoveryRunner | None = None,
        orphan_gc: OrphanGarbageCollector | None = None,
        metrics: IndexerMetrics | None = None,
        worker_id: str | None = None,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        heartbeat_interval_seconds: float | None = None,
        claim_poll_seconds: float = DEFAULT_CLAIM_POLL_SECONDS,
        reclaim_interval_seconds: float = DEFAULT_RECLAIM_INTERVAL_SECONDS,
        orphan_gc_interval_seconds: int = DEFAULT_ORPHAN_GC_INTERVAL_SECONDS,
        poller_enabled: bool = True,
        poll_tick_seconds: float = DEFAULT_POLL_TICK_SECONDS,
        discovery_enabled: bool = True,
        discovery_tick_seconds: float = DEFAULT_DISCOVERY_TICK_SECONDS,
        base_retry_backoff_seconds: int = DEFAULT_BASE_RETRY_BACKOFF_SECONDS,
        max_retry_backoff_seconds: int = DEFAULT_MAX_RETRY_BACKOFF_SECONDS,
        shutdown_grace_seconds: float = DEFAULT_SHUTDOWN_GRACE_SECONDS,
        lease_release_timeout_seconds: float = DEFAULT_LEASE_RELEASE_TIMEOUT_SECONDS,
        immediate_storage_delete: bool = False,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be >= 1.")

        self.state_store = state_store
        self.snapshot_store = snapshot_store
        self.builder = builder
        self.poller = poller
        self.discovery_runner = discovery_runner
        self.orphan_gc = orphan_gc
        self.metrics = metrics or IndexerMetrics()
        self.worker_id = (worker_id or default_worker_id()).strip()
        self.max_concurrency = int(max_concurrency)
        self.lease_seconds = int(lease_seconds)
        self.heartbeat_interval_seconds = (
            float(heartbeat_interval_seconds)
            if heartbeat_interval_seconds is not None
            else max(1.0, float(self.lease_seconds) / 3.0)
        )
        self.claim_poll_seconds = max(0.02, float(claim_poll_seconds))
        self.reclaim_interval_seconds = max(0.05, float(reclaim_interval_seconds))
        self.orphan_gc_interval_seconds = max(0, int(orphan_gc_interval_seconds))
        self.poller_enabled = bool(poller_enabled)
        self.poll_tick_seconds = max(0.05, float(poll_tick_seconds))
        self.discovery_enabled = bool(discovery_enabled)
        self.discovery_tick_seconds = max(0.05, float(discovery_tick_seconds))
        self.base_retry_backoff_seconds = max(0, int(base_retry_backoff_seconds))
        self.max_retry_backoff_seconds = max(1, int(max_retry_backoff_seconds))
        self.shutdown_grace_seconds = max(0.0, float(shutdown_grace_seconds))
        self.lease_release_timeout_seconds = max(0.5, float(lease_release_timeout_seconds))
        self.immediate_storage_delete = bool(immediate_storage_delete)

        self._stop_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._slot_tasks: list[asyncio.Task[None]] = []
        self._aux_tasks: list[asyncio.Task[None]] = []

    def _compute_retry_delay_seconds(self, attempts: int) -> int:
        exponent = max(0, attempts - 1)
        return min(self.max_retry_backoff_seconds, self.base_retry_backoff_seconds * (2**exponent))

    async def _delete_pruned_keys(self, keys: list[str]) -> None:
        await delete_pruned_snapshot_keys(self.snapshot_store, keys)

    async def _release_cancelled_job_lease(self, job: IndexJobRecord) -> None:
        release_fn = getattr(self.state_store, "release_job_lease", None)
        if callable(release_fn):
            await self.state_store.release_job_lease(
                job.id,
                self.worker_id,
                job.attempts,
                reason="Worker shutting down; lease released",
            )
            return
        await self.state_store.fail_job(
            job.id,
            self.worker_id,
            job.attempts,
            "Worker shutting down; lease released",
            retry_delay_seconds=0,
        )

    async def process_job(self, job: IndexJobRecord) -> JobOutcome:
        """Execute a single claimed job with background lease heartbeats, fencing, and retention pruning."""
        self.metrics.jobs_claimed.inc()
        self.metrics.jobs_active.inc()

        lease_lost = asyncio.Event()
        build_task: asyncio.Task[object] | None = None
        committed = False

        async def _heartbeat_loop() -> None:
            while not lease_lost.is_set():
                await asyncio.sleep(self.heartbeat_interval_seconds)
                try:
                    alive = await self.state_store.heartbeat_job(
                        job.id,
                        self.worker_id,
                        job.attempts,
                        lease_seconds=self.lease_seconds,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _logger.warning("Transient heartbeat error for job %s: %s", job.id, exc)
                    continue
                if not alive:
                    _logger.warning(
                        "Lost lease for job %s (repo_id=%s, worker_id=%s, attempts=%s); aborting build.",
                        job.id,
                        job.repo_id,
                        self.worker_id,
                        job.attempts,
                    )
                    lease_lost.set()
                    if build_task is not None and not build_task.done():
                        build_task.cancel()
                    return

        heartbeat_task = asyncio.create_task(_heartbeat_loop())

        async def _stop_heartbeat() -> None:
            if not heartbeat_task.done():
                heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await heartbeat_task

        try:
            repo = await self.state_store.get_repo(job.repo_id)
            if repo is None or not repo.enabled or not repo.index_enabled:
                reason = (
                    f"Repository {job.repo_id} no longer exists."
                    if repo is None
                    else f"Repository {repo.id} ({repo.slug}) is disabled for indexing."
                )
                await _stop_heartbeat()
                cancel_fn = getattr(self.state_store, "cancel_running_job", None)
                if callable(cancel_fn):
                    await self.state_store.cancel_running_job(job.id, self.worker_id, job.attempts, reason)
                else:
                    await self.state_store.fail_job(job.id, self.worker_id, job.attempts, reason, retry_delay_seconds=0)
                _logger.info("Job %s cancelled immediately because %s", job.id, reason)
                self.metrics.jobs_completed.inc(outcome="cancelled")
                return JobOutcome(job_id=job.id, repo_id=job.repo_id, status="cancelled", error=reason)

            settings = await self.state_store.get_server_settings()

            async def _pre_upload_fence() -> bool:
                if lease_lost.is_set():
                    return False
                ok = await self.state_store.heartbeat_job(
                    job.id,
                    self.worker_id,
                    job.attempts,
                    lease_seconds=self.lease_seconds,
                )
                if not ok:
                    lease_lost.set()
                return ok

            async def _commit_fenced(snapshot: SnapshotCreate, is_branch_head: bool) -> SnapshotRecord | None:
                res = await self.state_store.commit_snapshot_and_complete_job(
                    job.id,
                    self.worker_id,
                    job.attempts,
                    snapshot,
                    update_latest=is_branch_head,
                )
                if res is not None:
                    nonlocal committed
                    committed = True
                    if not heartbeat_task.done():
                        heartbeat_task.cancel()
                return res

            if lease_lost.is_set():
                raise LeaseLostError("Job lease lost before build started.")

            build_coro = self.builder.build_and_publish(
                repo,
                requested_sha=job.requested_sha,
                branch=job.branch,
                settings=settings,
                pre_upload_fence=_pre_upload_fence,
                commit_fn=_commit_fenced,
                job_id=job.id,
            )
            pub_task = asyncio.create_task(build_coro)
            build_task = pub_task
            try:
                published = await pub_task
            except asyncio.CancelledError:
                if not pub_task.done():
                    pub_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await pub_task
                stopping = self._stop_event is not None and self._stop_event.is_set()
                if lease_lost.is_set() and not stopping:
                    raise LeaseLostError("Job lease lost or cancelled during execution.") from None
                raise

            # DB commit succeeded: stop lease heartbeat immediately before any post-commit cleanup so a
            # committed job is never misclassified as failed/retried or lease-lost.
            committed = True
            await _stop_heartbeat()

            self.metrics.build_duration.observe(published.duration_seconds)
            self.metrics.incremental_seed.inc(outcome=published.seed_outcome)
            if published.evicted_mirror_repo_ids:
                self.metrics.mirror_evictions.inc(float(len(published.evicted_mirror_repo_ids)))

            pruned_keys: list[str] = []
            max_snapshots = repo.max_snapshots or (settings.default_max_snapshots if settings is not None else 5)
            try:
                async with self.state_store.repo_lock(repo.id) as lock_acquired:
                    pruned_keys = await self.state_store.prune_old_snapshots(
                        repo.id,
                        max_snapshots=max_snapshots,
                        branch=published.snapshot.branch,
                    )
                    if self.immediate_storage_delete and pruned_keys and lock_acquired:
                        await self._delete_pruned_keys(pruned_keys)
                    elif self.immediate_storage_delete and pruned_keys:
                        pruned_keys = []
            except Exception as prune_exc:
                _logger.warning(
                    "Post-commit snapshot pruning failed for committed job %s (repo_id=%s); keeping job succeeded: %s",
                    job.id,
                    job.repo_id,
                    prune_exc,
                )
                pruned_keys = []

            self.metrics.jobs_completed.inc(outcome="succeeded")
            return JobOutcome(
                job_id=job.id,
                repo_id=job.repo_id,
                status="succeeded",
                snapshot=published.snapshot,
                pruned_keys=tuple(pruned_keys),
            )
        except LeaseLostError as exc:
            _logger.warning("Job %s aborted cleanly due to lost lease: %s", job.id, exc)
            self.metrics.jobs_completed.inc(outcome="lease_lost")
            return JobOutcome(job_id=job.id, repo_id=job.repo_id, status="lease_lost", error=str(exc))
        except asyncio.CancelledError:
            await _stop_heartbeat()
            if not committed and not lease_lost.is_set():
                try:
                    await asyncio.wait_for(
                        asyncio.shield(self._release_cancelled_job_lease(job)),
                        timeout=self.lease_release_timeout_seconds,
                    )
                    _logger.info("Released lease for cancelled active job %s (repo_id=%s).", job.id, job.repo_id)
                except (TimeoutError, Exception) as rel_exc:
                    _logger.warning("Failed to release lease for cancelled job %s: %s", job.id, rel_exc)
            raise
        except Exception as exc:
            raw_error = str(exc) or exc.__class__.__name__
            error_text = redact_secrets(
                raw_error,
                [self.builder.embed_internal_token] if self.builder.embed_internal_token else (),
            )
            retry_delay = self._compute_retry_delay_seconds(job.attempts)
            _logger.warning(
                "Job %s (repo_id=%s, attempt %s/%s) failed: %s",
                job.id,
                job.repo_id,
                job.attempts,
                job.max_attempts,
                error_text,
            )
            await self.state_store.fail_job(
                job.id,
                self.worker_id,
                job.attempts,
                error_text,
                retry_delay_seconds=retry_delay,
            )
            final_status: JobOutcomeStatus = "failed" if job.attempts >= job.max_attempts else "retried"
            self.metrics.jobs_completed.inc(outcome=final_status)
            return JobOutcome(job_id=job.id, repo_id=job.repo_id, status=final_status, error=error_text)
        finally:
            await _stop_heartbeat()
            self.metrics.jobs_active.dec()

    async def claim_and_process_one(self) -> JobOutcome | None:
        """Claim the next ready job from PostgreSQL and execute it, or return None if queue is empty."""
        job = await self.state_store.claim_next_job(self.worker_id, lease_seconds=self.lease_seconds)
        if job is None:
            return None
        return await self.process_job(job)

    async def run_reclaim_once(self) -> int:
        """Reclaim expired running jobs and record metrics."""
        reclaimed = await self.state_store.reclaim_expired_jobs(
            base_backoff_seconds=self.base_retry_backoff_seconds,
            max_backoff_seconds=self.max_retry_backoff_seconds,
        )
        if reclaimed > 0:
            self.metrics.jobs_reclaimed.inc(float(reclaimed))
        return reclaimed

    async def run_orphan_gc_once(self) -> int:
        """Execute one leader-elected orphan GC pass and update metrics."""
        if self.orphan_gc is None:
            return 0
        try:
            res = await self.orphan_gc.run_once()
        except Exception as exc:
            _logger.warning("Orphan GC sweep failed: %s", exc)
            self.metrics.orphan_gc_runs.inc(outcome="error")
            return 0
        if not res.acquired_lock:
            self.metrics.orphan_gc_runs.inc(outcome="skipped_not_leader")
            return 0
        self.metrics.orphan_gc_runs.inc(outcome="completed")
        if res.deleted > 0:
            self.metrics.orphan_gc_deleted.inc(float(res.deleted))
        return res.deleted

    async def _worker_slot_loop(self, slot_index: int, stop_event: asyncio.Event) -> None:
        _logger.debug("Worker slot %d started for %s", slot_index, self.worker_id)
        while not stop_event.is_set():
            try:
                outcome = await self.claim_and_process_one()
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.exception("Worker slot %d encountered an unexpected error.", slot_index)
                outcome = None

            if outcome is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=self.claim_poll_seconds)

    async def refresh_queue_metrics_once(self) -> QueueHealthMetrics | None:
        """Refresh cluster queue depth, oldest runnable job age, and stale-repository Prometheus gauges."""
        try:
            snapshot = await self.state_store.get_queue_health_metrics(poller_enabled=self.poller_enabled)
        except Exception as exc:
            _logger.warning("Failed to refresh queue health gauges: %s", exc)
            return None
        self.metrics.jobs_queued.set(snapshot.jobs_queued)
        self.metrics.oldest_queued_job_age_seconds.set(snapshot.oldest_queued_job_age_seconds)
        self.metrics.repos_stale_total.set(snapshot.repos_stale)
        return snapshot

    async def _reclaim_loop(self, stop_event: asyncio.Event) -> None:
        last_metrics_refresh = -math.inf
        refresh_interval = max(15.0, self.reclaim_interval_seconds)
        while not stop_event.is_set():
            try:
                await self.run_reclaim_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.exception("Expired-job reclaim loop encountered an unexpected error.")
            now_mono = time.monotonic()
            if now_mono - last_metrics_refresh >= refresh_interval:
                await self.refresh_queue_metrics_once()
                last_metrics_refresh = now_mono
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=self.reclaim_interval_seconds)

    async def _orphan_gc_loop(self, stop_event: asyncio.Event) -> None:
        interval = float(self.orphan_gc_interval_seconds)
        while not stop_event.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            if stop_event.is_set():
                break
            await self.run_orphan_gc_once()

    def start(self) -> None:
        """Start concurrent worker slots, reclaimer, optional poller, optional discovery loop, and orphan GC."""
        if self._tasks:
            return
        stop_event = asyncio.Event()
        self._stop_event = stop_event

        for slot in range(self.max_concurrency):
            task = asyncio.create_task(self._worker_slot_loop(slot, stop_event))
            self._slot_tasks.append(task)
            self._tasks.append(task)

        aux: list[asyncio.Task[None]] = [asyncio.create_task(self._reclaim_loop(stop_event))]
        if self.poller_enabled and self.poller is not None:
            aux.append(asyncio.create_task(self.poller.run_forever(stop_event, tick_seconds=self.poll_tick_seconds)))
        if self.discovery_enabled and self.discovery_runner is not None:
            aux.append(
                asyncio.create_task(
                    self.discovery_runner.run_forever(stop_event, tick_seconds=self.discovery_tick_seconds)
                )
            )
        if self.orphan_gc is not None and self.orphan_gc_interval_seconds > 0:
            aux.append(asyncio.create_task(self._orphan_gc_loop(stop_event)))
        self._aux_tasks.extend(aux)
        self._tasks.extend(aux)

    async def stop(self, *, grace_seconds: float | None = None) -> None:
        """Stop claiming new jobs, allow bounded grace drain for active jobs, release cancelled leases, and drain cleanups."""
        if self._stop_event is not None:
            self._stop_event.set()
        slot_tasks = list(self._slot_tasks)
        aux_tasks = list(self._aux_tasks)
        self._slot_tasks.clear()
        self._aux_tasks.clear()
        self._tasks.clear()

        # Cancel background auxiliary loops immediately once stop_event is set.
        for task in aux_tasks:
            if not task.done():
                task.cancel()
        if aux_tasks:
            await asyncio.gather(*aux_tasks, return_exceptions=True)

        # Allow a bounded grace drain window for in-flight worker slots to finish naturally before cancelling.
        effective_grace = self.shutdown_grace_seconds if grace_seconds is None else max(0.0, float(grace_seconds))
        pending_slots = [t for t in slot_tasks if not t.done()]
        if pending_slots and effective_grace > 0.0:
            _done, still_pending = await asyncio.wait(pending_slots, timeout=effective_grace)
            pending_slots = list(still_pending)

        for task in pending_slots:
            if not task.done():
                task.cancel()
        if slot_tasks:
            await asyncio.gather(*slot_tasks, return_exceptions=True)

        await self.builder.drain_background_cleanups()
        if self.discovery_runner is not None:
            await self.discovery_runner.aclose()


def build_worker_runtime(
    *,
    state_store: WorkerIndexerRepository,
    snapshot_store: SnapshotStore,
    config: IndexerWorkerConfig,
    host_env: Mapping[str, str] | None = None,
    allow_local_paths: bool = False,
) -> tuple[IndexerWorker, FastAPI]:
    """Assemble MirrorCache, Builder, Poller, DiscoveryRunner, OrphanGC, IndexerWorker, and :8083 FastAPI ops app."""
    metrics = IndexerMetrics()
    mirror_cache = MirrorCache(
        config.work_dir,
        max_mirror_disk_mb=config.max_mirror_disk_mb,
        allowed_secret_envs=config.allowed_secret_envs,
        allowed_secret_file_dirs=config.allowed_secret_file_dirs,
        host_env=host_env,
        allow_local_paths=allow_local_paths,
        allow_private_host=config.allow_private_clone_hosts,
        allow_loopback=config.allow_loopback_clone_hosts,
    )
    builder = IncrementalSnapshotBuilder(
        state_store=state_store,
        snapshot_store=snapshot_store,
        mirror_cache=mirror_cache,
        eidos_binary=config.eidos_binary,
        embed_service_url=config.embed_service_url,
        embed_internal_token=config.embed_internal_token,
        build_timeout_seconds=config.build_timeout_seconds,
        portal_build_timeout_seconds=config.portal_build_timeout_seconds,
        host_env=host_env,
    )
    poller = RepoPoller(
        state_store=state_store,
        mirror_cache=mirror_cache,
        snapshot_store=snapshot_store,
        metrics=metrics,
        poll_concurrency=config.poll_concurrency,
        max_matched_branches_per_repo=config.max_matched_branches_per_repo,
    )
    discovery_runner = DiscoveryRunner(
        state_store=state_store,
        metrics=metrics,
        allowed_secret_envs=config.allowed_secret_envs,
        allowed_secret_file_dirs=config.allowed_secret_file_dirs,
        github_app_token_manager=mirror_cache.github_app_token_manager,
        host_env=host_env,
        allow_private_clone_hosts=config.allow_private_clone_hosts,
        allow_loopback_clone_hosts=config.allow_loopback_clone_hosts,
        discovery_concurrency=config.discovery_concurrency,
        http_timeout_seconds=config.discovery_http_timeout_seconds,
        max_pages=config.discovery_max_pages,
        base_backoff_seconds=config.discovery_base_backoff_seconds,
        max_backoff_seconds=config.discovery_max_backoff_seconds,
    )
    orphan_gc = OrphanGarbageCollector(
        state_store=state_store,
        snapshot_store=snapshot_store,
        lease_seconds=config.lease_seconds,
        orphan_min_age_seconds=config.orphan_min_age_seconds,
        leader_lock_key=ORPHAN_GC_LEADER_LOCK_KEY,
    )
    worker = IndexerWorker(
        state_store=state_store,
        snapshot_store=snapshot_store,
        builder=builder,
        poller=poller,
        discovery_runner=discovery_runner,
        orphan_gc=orphan_gc,
        metrics=metrics,
        worker_id=config.worker_id,
        max_concurrency=config.max_concurrency,
        lease_seconds=config.lease_seconds,
        claim_poll_seconds=config.claim_poll_seconds,
        reclaim_interval_seconds=config.reclaim_interval_seconds,
        orphan_gc_interval_seconds=config.orphan_gc_interval_seconds,
        poller_enabled=config.poller_enabled,
        poll_tick_seconds=config.poll_tick_seconds,
        discovery_enabled=config.discovery_enabled,
        discovery_tick_seconds=config.discovery_tick_seconds,
        base_retry_backoff_seconds=config.base_retry_backoff_seconds,
        max_retry_backoff_seconds=config.max_retry_backoff_seconds,
        shutdown_grace_seconds=config.shutdown_grace_seconds,
    )

    @contextlib.asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        worker.start()
        try:
            yield
        finally:
            await worker.stop()
            mirror_cache.close()

    app = build_indexer_health_app(
        state_store=state_store,
        snapshot_store=snapshot_store,
        metrics=metrics,
        worker_id=config.worker_id,
        lifespan=_lifespan,
    )
    return worker, app


def serve_worker_indexer(*, host: str = "127.0.0.1", port: int = 8083) -> None:
    """Start the stateless worker-indexer daemon and :8083 health/metrics HTTP server."""
    configure_json_logging("eidos-factory-worker-indexer")
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("Required environment variable 'DATABASE_URL' is not set for worker-indexer.")

    config = load_worker_config_from_env()
    engine = create_async_db_engine(database_url)
    state_store = PostgresWorkerIndexerRepository(engine)
    snapshot_store = create_snapshot_store_from_env()

    worker, _inner_app = build_worker_runtime(
        state_store=state_store,
        snapshot_store=snapshot_store,
        config=config,
    )

    @contextlib.asynccontextmanager
    async def _managed_lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        worker.start()
        try:
            yield
        finally:
            await worker.stop()
            worker.builder.mirror_cache.close()
            await snapshot_store.aclose()
            await engine.dispose()

    app = build_indexer_health_app(
        state_store=state_store,
        snapshot_store=snapshot_store,
        metrics=worker.metrics,
        worker_id=config.worker_id,
        lifespan=_managed_lifespan,
    )
    _logger.info(
        "Starting worker-indexer daemon worker_id=%s concurrency=%d poller=%s discovery=%s on %s:%d",
        config.worker_id,
        config.max_concurrency,
        config.poller_enabled,
        config.discovery_enabled,
        host,
        port,
    )
    uvicorn.run(app, host=host, port=port, log_config=None)


__all__ = [
    "DEFAULT_BASE_RETRY_BACKOFF_SECONDS",
    "DEFAULT_CLAIM_POLL_SECONDS",
    "DEFAULT_INDEXER_WORK_DIR",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_MAX_CONCURRENCY",
    "DEFAULT_MAX_RETRY_BACKOFF_SECONDS",
    "DEFAULT_ORPHAN_GC_INTERVAL_SECONDS",
    "DEFAULT_RECLAIM_INTERVAL_SECONDS",
    "IndexerWorker",
    "IndexerWorkerConfig",
    "JobOutcome",
    "JobOutcomeStatus",
    "build_worker_runtime",
    "load_worker_config_from_env",
    "serve_worker_indexer",
]
