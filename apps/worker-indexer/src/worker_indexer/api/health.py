"""FastAPI operational HTTP server (:8083) exposing /healthz, /readyz, and Prometheus /metrics."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Literal

from fastapi import FastAPI, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict

from factory_core.observability import CONTENT_TYPE_PROMETHEUS, MetricsRegistry
from factory_core.storage import SnapshotStore
from factory_core.version import __version__
from worker_indexer.repositories import WorkerIndexerRepository

_logger = logging.getLogger(__name__)

BUILD_DURATION_BUCKETS: tuple[float, ...] = (0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0)


class HealthResponse(BaseModel):
    """Pydantic v2 response payload for GET /healthz."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ok"] = "ok"
    service: str = "eidos-factory-worker-indexer"
    worker_id: str
    version: str = __version__


class ReadyResponse(BaseModel):
    """Pydantic v2 response payload for GET /readyz."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ready", "degraded"]
    service: str = "eidos-factory-worker-indexer"
    worker_id: str
    db_ok: bool
    storage_ok: bool


class IndexerMetrics:
    """Prometheus metrics bundle for worker-indexer job execution, seeding, polling, and orphan GC."""

    def __init__(self, registry: MetricsRegistry | None = None) -> None:
        self.registry = registry or MetricsRegistry()
        self.jobs_claimed = self.registry.counter(
            "indexer_jobs_claimed_total",
            "Total index jobs claimed by this worker.",
        )
        self.jobs_completed = self.registry.counter(
            "indexer_jobs_completed_total",
            "Total index jobs finished by outcome (succeeded, failed, retried, lease_lost, cancelled).",
            labels=("outcome",),
        )
        self.jobs_reclaimed = self.registry.counter(
            "indexer_jobs_reclaimed_total",
            "Total expired running jobs reclaimed by this worker.",
        )
        self.jobs_active = self.registry.gauge(
            "indexer_jobs_active",
            "Number of index jobs currently executing on this worker.",
        )
        self.jobs_queued = self.registry.gauge(
            "indexer_jobs_queued",
            "Current number of queued index jobs across the cluster.",
        )
        self.oldest_queued_job_age_seconds = self.registry.gauge(
            "indexer_oldest_queued_job_age_seconds",
            "Age in seconds of the oldest runnable queued index job (0 when empty).",
        )
        self.repos_stale_total = self.registry.gauge(
            "indexer_repos_stale_total",
            "Current number of enabled indexable repositories with poll failures, overdue polls, or missing snapshots.",
        )
        self.build_duration = self.registry.histogram(
            "indexer_build_duration_seconds",
            "Wall-clock duration of Eidos snapshot builds in seconds.",
            buckets=BUILD_DURATION_BUCKETS,
        )
        self.incremental_seed = self.registry.counter(
            "indexer_incremental_seed_total",
            "Incremental prior-snapshot seed attempts by outcome (hit, miss, corrupt).",
            labels=("outcome",),
        )
        self.mirror_evictions = self.registry.counter(
            "indexer_mirror_evictions_total",
            "Total LRU bare Git mirror evictions due to disk budget.",
        )
        self.poller_checks = self.registry.counter(
            "indexer_poller_checks_total",
            "Total git ls-remote repository checks by outcome (enqueued, unchanged, failed).",
            labels=("outcome",),
        )
        self.poller_cycles = self.registry.counter(
            "indexer_poller_cycles_total",
            "Total poller cycles attempted by leader lock acquisition (true, false).",
            labels=("leader",),
        )
        self.poller_branches_capped = self.registry.counter(
            "indexer_poller_branches_capped_total",
            "Total matched remote branches dropped due to max_matched_branches_per_repo cap.",
        )
        self.orphan_gc_deleted = self.registry.counter(
            "indexer_orphan_gc_deleted_total",
            "Total unreferenced grace-aged snapshot objects deleted by orphan GC.",
        )
        self.orphan_gc_runs = self.registry.counter(
            "indexer_orphan_gc_runs_total",
            "Total orphan GC sweeps by outcome (completed, skipped_not_leader, error).",
            labels=("outcome",),
        )
        self.discovery_cycles = self.registry.counter(
            "indexer_discovery_cycles_total",
            "Total org/group discovery cycles attempted by leader lock acquisition (true, false).",
            labels=("leader",),
        )
        self.discovery_sources_synced = self.registry.counter(
            "indexer_discovery_sources_synced_total",
            "Total discovery source sync attempts by forge and outcome (ok, webhook_error, rate_limited, error).",
            labels=("forge", "outcome"),
        )
        self.discovery_repos = self.registry.counter(
            "indexer_discovery_repos_total",
            "Total repository mutations performed by auto-discovery (registered, updated, enabled, disabled).",
            labels=("action",),
        )
        # Pre-initialize alerted labeled outcome series to 0 so Prometheus increase(...[15m]) captures the first event.
        self.poller_checks.inc(0.0, outcome="failed")
        for forge in ("github", "gitlab"):
            self.discovery_sources_synced.inc(0.0, forge=forge, outcome="rate_limited")
            self.discovery_sources_synced.inc(0.0, forge=forge, outcome="webhook_error")


def build_indexer_health_app(
    *,
    state_store: WorkerIndexerRepository,
    snapshot_store: SnapshotStore,
    metrics: IndexerMetrics | MetricsRegistry | None = None,
    worker_id: str = "worker-indexer",
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
) -> FastAPI:
    """Construct the :8083 FastAPI ops app exposing /healthz, /readyz, and /metrics."""
    if isinstance(metrics, IndexerMetrics):
        registry = metrics.registry
    elif isinstance(metrics, MetricsRegistry):
        registry = metrics
    else:
        registry = IndexerMetrics().registry

    app = FastAPI(
        title="eidos-factory-worker-indexer",
        version=__version__,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        return HealthResponse(worker_id=worker_id)

    @app.get("/readyz", response_model=ReadyResponse)
    async def readyz(response: Response) -> ReadyResponse:
        try:
            db_ok = bool(await state_store.check_health())
        except Exception as exc:
            _logger.warning("worker-indexer /readyz DB check failed: %s", exc)
            db_ok = False

        try:
            storage_ok = bool(await snapshot_store.check_health())
        except Exception as exc:
            _logger.warning("worker-indexer /readyz storage check failed: %s", exc)
            storage_ok = False

        ready = db_ok and storage_ok
        response.status_code = 200 if ready else 503
        return ReadyResponse(
            status="ready" if ready else "degraded",
            worker_id=worker_id,
            db_ok=db_ok,
            storage_ok=storage_ok,
        )

    @app.get("/metrics", response_class=PlainTextResponse)
    async def prometheus_metrics() -> PlainTextResponse:
        return PlainTextResponse(
            content=registry.render_prometheus(),
            status_code=200,
            media_type=CONTENT_TYPE_PROMETHEUS,
        )

    return app


__all__ = [
    "BUILD_DURATION_BUCKETS",
    "HealthResponse",
    "IndexerMetrics",
    "ReadyResponse",
    "build_indexer_health_app",
]
