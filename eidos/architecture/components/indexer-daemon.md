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
Implements the stateless `worker-indexer` runtime (`IndexerWorker`, frozen Pydantic v2 `IndexerWorkerConfig` including `portal_build_timeout_seconds`, bounded `max_matched_branches_per_repo` via `INDEXER_MAX_MATCHED_BRANCHES_PER_REPO`, and `allow_private_clone_hosts` / `allow_loopback_clone_hosts` forwarded into both `MirrorCache` and discovery clients, `serve_worker_indexer`), concurrent leader-elected Git poller (`RepoPoller` batch-loading `forge_credentials` profiles via `get_forge_credentials_by_ids` and failing closed with backoff on missing/mismatched profiles), leader-elected GitHub Org / GitLab Group auto-discovery runner (`DiscoveryRunner` wired to `GitHubAppTokenManager` and `allowed_secret_file_dirs` for reusable `github_app` and `pat` credential profiles, rejecting cross-host `api_base_url` origin mismatches before minting any token via `validate_api_base_origin_match`, pinning one shared normalized `api_base_url` for both token minting and HTTP discovery calls, passing a per-request `auth_headers_provider` across paginated `list_repos`, `has_eidos_dir`, and fallback `ensure_push_webhook` calls for proactive refresh and single cached GitHub App `401` invalidation/retry without evicting on repo-level `403`, propagating `credential_profile_id` with `token_env=None` onto newly discovered repos, isolating optional `webhook_token_env` with fail-closed `webhook_errors` reporting, and scrubbing all tokens/JWTs/PATs/PEMs via `redact_secrets`, plus `GitHubDiscoveryClient` and `GitLabDiscoveryClient` with same-origin RFC 8288 pagination, rate-limit HTTP-date/delta backoff, per-source fault isolation, archived/disabled/pending-delete auto-disable, empty-repo skipping, and idempotent push webhook provisioning), and `:8083` FastAPI observability server (`build_indexer_health_app` returning Pydantic v2 `HealthResponse` / `ReadyResponse` and Prometheus `/metrics` including `indexer_jobs_queued`, `indexer_oldest_queued_job_age_seconds`, `indexer_repos_stale_total` refreshed periodically via `IndexerWorker.refresh_queue_metrics_once` inside `_reclaim_loop`, `indexer_poller_branches_capped_total`, and `indexer_discovery_*`). Claims `index_jobs` via PostgreSQL `FOR UPDATE SKIP LOCKED` up to `INDEXER_MAX_CONCURRENCY`, maintains background lease heartbeats (`lease_seconds / 3`), verifies lease ownership prior to upload and commits via fenced atomic `commit_snapshot_and_complete_job(..., update_latest=is_branch_head)`, deletes per-`(repo_id, branch)` pruned snapshot keys and trailing-`/` `portals/` prefixes (`branch=published.snapshot.branch`) under `repo_lock(repo.id)` to prevent cross-branch S3 pruning races, sweeps expired leases (`reclaim_expired_jobs`), triggers periodic leader-locked orphan GC, and polls due repositories concurrently via `MirrorCache.ls_remote_heads` (`git ls-remote --heads`) filtered with `validate_branch_name` + `match_tracked_branches` with deterministic `max_matched_branches_per_repo` capping (keeping `default_branch` first), batched `get_branch_latest_snapshots_for_repo`, zero-match glob `unchanged` handling, `clear_last_remote_sha` + legacy `last_remote_sha` upgrade fallback strictly when `branch_heads` is empty, deleted/untracked branch snapshot & portal pruning under `repo_lock`, jitter, and per-repo failure backoff.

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
- `RequestAuthProvider`
- `ResolvedRequestAuth`
- `build_indexer_health_app`
- `HealthResponse`
- `ReadyResponse`
- `IndexerMetrics`
