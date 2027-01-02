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
Implements the stateless `worker-indexer` runtime (`IndexerWorker`, frozen Pydantic v2 `IndexerWorkerConfig` including `portal_build_timeout_seconds`, `shutdown_grace_seconds` / `DEFAULT_SHUTDOWN_GRACE_SECONDS`, bounded `max_matched_branches_per_repo` via `INDEXER_MAX_MATCHED_BRANCHES_PER_REPO`, and `allow_private_clone_hosts` / `allow_loopback_clone_hosts` forwarded into both `MirrorCache` and discovery clients, `serve_worker_indexer`), concurrent leader-elected Git poller (`RepoPoller` batch-loading `forge_credentials` profiles via `get_forge_credentials_by_ids` and failing closed with backoff on missing/mismatched profiles, defaulting to `immediate_storage_delete=False` and using shared `delete_pruned_snapshot_keys` when immediate deletion is explicitly enabled), leader-elected GitHub Org / GitLab Group auto-discovery runner (`DiscoveryRunner` wired to `GitHubAppTokenManager` with scoped `GITHUB_APP_PERMISSIONS_READ` for listing vs `GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN` for webhook fallback, DNS-resolved IP SSRF validation + `trust_env=False`, and `allowed_secret_file_dirs` for reusable `github_app` and `pat` credential profiles, rejecting cross-host `api_base_url` origin mismatches before minting any token via `validate_api_base_origin_match`, pinning one shared normalized `api_base_url` for both token minting and HTTP discovery calls, passing a per-request `auth_headers_provider` across paginated `list_repos`, `has_eidos_dir`, and fallback `ensure_push_webhook` calls for proactive refresh and single cached GitHub App `401` invalidation/retry without evicting on repo-level `403`, catching post-listing DB/concurrency errors with clean source-deletion abort and guaranteed `next_sync_at` backoff, migrating single-default `tracked_branches` + enqueueing rebuilds on default-branch rename, validating strict positive numeric GitLab `forge_project_id`, detecting GitHub secondary rate limits with shared fan-out abort, propagating `credential_profile_id` with `token_env=None` onto newly discovered repos, isolating optional `webhook_token_env` with fail-closed `webhook_errors` reporting, and scrubbing all tokens/JWTs/PATs/PEMs via `redact_secrets`, plus `GitHubDiscoveryClient` and `GitLabDiscoveryClient` with same-origin RFC 8288 pagination, rate-limit HTTP-date/delta backoff, per-source fault isolation, archived/disabled/pending-delete auto-disable, empty-repo skipping, and idempotent push webhook provisioning), and `:8083` FastAPI observability server (`build_indexer_health_app` returning Pydantic v2 `HealthResponse` / `ReadyResponse` verifying core DB tables via `to_regclass` and Prometheus `/metrics` including `indexer_jobs_queued`, `indexer_oldest_queued_job_age_seconds`, `indexer_repos_stale_total` refreshed periodically via `IndexerWorker.refresh_queue_metrics_once` inside `_reclaim_loop`, `indexer_poller_branches_capped_total`, and `indexer_discovery_*`). Claims `index_jobs` via PostgreSQL `FOR UPDATE SKIP LOCKED` up to `INDEXER_MAX_CONCURRENCY`, maintains background lease heartbeats (`lease_seconds / 3`) stopped immediately upon DB commit, transitions jobs for deleted/disabled repos immediately to terminal `cancelled` via `cancel_running_job`, drains active tasks within bounded `shutdown_grace_seconds` on `SIGTERM`/`stop()` and releases cancelled leases via shielded `release_job_lease` before draining background cleanups and closing `mirror_cache`, verifies lease ownership prior to upload and commits via fenced atomic `commit_snapshot_and_complete_job(..., update_latest=is_branch_head)`, prunes retained DB rows under `repo_lock(repo.id)` (warning-only on pruning error; defaulting `immediate_storage_delete=False` so `OrphanGarbageCollector` sweeps aged objects under `ORPHAN_GC_LEADER_LOCK_KEY`), sweeps expired leases (`reclaim_expired_jobs`), triggers periodic leader-locked orphan GC, and polls due repositories concurrently via `MirrorCache.ls_remote_heads` (`git ls-remote --heads`) filtered with `validate_branch_name` + `match_tracked_branches` with deterministic `max_matched_branches_per_repo` capping (keeping `default_branch` first), batched `get_branch_latest_snapshots_for_repo`, zero-match glob `unchanged` handling, `clear_last_remote_sha` + legacy `last_remote_sha` upgrade fallback strictly when `branch_heads` is empty, deleted/untracked branch snapshot DB pruning under `repo_lock`, jitter, and per-repo failure backoff.

## Public Surface
- `DEFAULT_SHUTDOWN_GRACE_SECONDS`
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
