---
type: tech/component
id: CMP-INDEXER-DAEMON
title: "SKIP LOCKED Job Worker, Leader Poller & Health Server"
container: CNT-WORKER-INDEXER
status: active
source_path:
  - "apps/worker-indexer/src/worker_indexer/config/settings.py"
  - "apps/worker-indexer/src/worker_indexer/services/worker.py"
  - "apps/worker-indexer/src/worker_indexer/services/poller.py"
  - "apps/worker-indexer/src/worker_indexer/services/discovery.py"
  - "apps/worker-indexer/src/worker_indexer/api/health.py"
domain: DOM-REMOTE-INDEXING
---
# Component: SKIP LOCKED Job Worker, Leader Poller & Health Server

## Responsibility
Implements the stateless `worker-indexer` runtime (`IndexerWorker`, frozen Pydantic v2 `IndexerWorkerConfig`, `serve_worker_indexer`, forwarding `allow_private_clone_hosts` / `allow_loopback_clone_hosts` into both `MirrorCache` and discovery clients), concurrent leader-elected Git poller (`RepoPoller`), leader-elected GitHub Org / GitLab Group auto-discovery runner (`DiscoveryRunner`, `GitHubDiscoveryClient`, `GitLabDiscoveryClient` with same-origin RFC 8288 pagination, rate-limit HTTP-date/delta backoff, per-source fault isolation, archived/disabled/pending-delete auto-disable, empty-repo skipping, and idempotent push webhook provisioning with `webhook_error` outcome reporting), and `:8083` FastAPI observability server (`build_indexer_health_app` returning Pydantic v2 `HealthResponse` / `ReadyResponse` and Prometheus `/metrics`). Claims `index_jobs` via PostgreSQL `FOR UPDATE SKIP LOCKED` up to `INDEXER_MAX_CONCURRENCY`, maintains background lease heartbeats (`lease_seconds / 3`), verifies lease ownership prior to upload and commits via fenced atomic `commit_snapshot_and_complete_job(..., update_latest=is_default_head)`, deletes only per-job pruned snapshot keys, sweeps expired leases (`reclaim_expired_jobs`), triggers periodic leader-locked orphan GC, and polls due repositories concurrently via `git ls-remote` with jitter and per-repo failure backoff.

## Public Surface
- `IndexerWorker`
- `IndexerWorkerConfig`
- `JobOutcome`
- `JobOutcomeStatus`
- `load_worker_config_from_env`
- `build_worker_runtime`
- `serve_worker_indexer`
- `RepoPoller`
- `PollCycleResult`
- `DiscoveredRepo`
- `DiscoveryCycleResult`
- `DiscoveryRunner`
- `DiscoverySyncResult`
- `ForgeAuthHeaderProvider`
- `ForgeDiscoveryClient`
- `ForgeDiscoveryError`
- `ForgeRateLimitError`
- `GitHubDiscoveryClient`
- `GitLabDiscoveryClient`
- `build_indexer_health_app`
- `HealthResponse`
- `ReadyResponse`
- `IndexerMetrics`
