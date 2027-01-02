---
type: tech/component
id: CMP-WORKER-INDEXER-REPOSITORY
title: "worker-indexer PostgreSQL Job Queue & Snapshot Repository"
container: CNT-WORKER-INDEXER
status: active
source_path:
  - "apps/worker-indexer/src/worker_indexer/repositories/protocol.py"
  - "apps/worker-indexer/src/worker_indexer/repositories/postgres.py"
domain: DOM-REMOTE-INDEXING
---
# Component: worker-indexer PostgreSQL Job Queue & Snapshot Repository

## Responsibility
Service-owned PostgreSQL 18 repository (`WorkerIndexerRepository` protocol and `PostgresWorkerIndexerRepository` built on `factory_core.db.{engine,types}` and `worker_indexer.db.models`) encapsulating strictly the persistence queries required by `CNT-WORKER-INDEXER`: DB health probe verifying core tables (`snapshots`, `index_jobs`, `repo_poll_state`, `repos`) exist via PostgreSQL `to_regclass` within 2s, `server_settings`, `repos`, and read-only `forge_credentials` lookup (`get_forge_credential`, `get_forge_credentials_by_ids`), per-`(repo_id, branch)` snapshot commit (including `portal_prefix`, `portal_built_at`, `portal_warning`)/lookup (`get_branch_latest_snapshots_for_repo`)/retention pruning (`prune_old_snapshots`, `prune_branch_snapshots` skipping active branches, protecting shared cross-branch object keys and portal prefixes via `keep_portals`, returning trailing-`/` portal prefixes when unreferenced, and deferring S3 deletes while another repo job is running)/object-key inventory/`list_all_portal_prefixes`, coalescing job enqueue (`enqueue_index_job_in_session` on `(repo_id, branch)`), single-row `FOR UPDATE SKIP LOCKED` + per-repo advisory-lock claiming with `skipped_repo_ids` exclusion to avoid cross-repo starvation, fenced `(id, worker_id, attempts)` heartbeats and atomic snapshot completion verifying `snapshot.branch == job.branch` with monotonic per-`(repo_id, branch)` `is_latest`, immediate terminal `cancel_running_job` for deleted/disabled repos, graceful shutdown `release_job_lease` requeuing without burning retry attempts, race-free per-`(repo_id, branch)` superseding failure/backoff and expired-lease recovery, due-poll repository queries excluding `poll_interval_seconds <= 0` in SQL and poll backoff updates persisting `branch_heads` (and `clear_last_remote_sha`), discovery source listing/status recording/non-hijacking repo upsert (initializing `tracked_branches=[default_branch]`, migrating single-default `tracked_branches` on default-branch rename with `default_branch_changed`, propagating `credential_profile_id` with `token_env=None`, and preserving custom `tracked_branches` and manual `github_app_id`/`credential_profile_id` overrides on update)/soft-disable and audit event append, queue stats, runnable queue lag and stale-repo aggregates (`get_queue_health_metrics` -> `QueueHealthMetrics`), per-repo session `repo_lock`, and session-level `leader_lock` with connection invalidation on failure. Test-only in-memory fakes reside strictly in `apps/worker-indexer/tests/fakes.py`.

## Public Surface
- `DiscoveredRepoOutcome`
- `DiscoveredRepoUpsertResult`
- `QueueHealthMetrics`
- `WorkerIndexerRepository`
- `PostgresWorkerIndexerRepository`
