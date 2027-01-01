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
Service-owned PostgreSQL 18 repository (`WorkerIndexerRepository` protocol and `PostgresWorkerIndexerRepository` built on `factory_core.db.{engine,models,types}`) encapsulating strictly the persistence queries required by `CNT-WORKER-INDEXER`: DB health probe, `server_settings` and `repos` lookup, per-`(repo_id, branch)` snapshot commit/lookup/retention pruning (protecting shared cross-branch object keys)/object-key inventory, coalescing job enqueue (`enqueue_index_job_in_session` on `(repo_id, branch)`), single-row `FOR UPDATE SKIP LOCKED` + per-repo advisory-lock claiming, fenced `(id, worker_id, attempts)` heartbeats and atomic snapshot completion with monotonic per-`(repo_id, branch)` `is_latest`, race-free per-`(repo_id, branch)` superseding failure/backoff and expired-lease recovery, due-poll repository queries and poll backoff updates persisting `branch_heads`, queue stats, and session-level `leader_lock` with connection invalidation on failure. Test-only in-memory fakes reside strictly in `apps/worker-indexer/tests/fakes.py`.

## Public Surface
- `WorkerIndexerRepository`
- `PostgresWorkerIndexerRepository`
