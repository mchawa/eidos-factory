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
Service-owned PostgreSQL 18 repository (`WorkerIndexerRepository` protocol and `PostgresWorkerIndexerRepository` built on `factory_core.db.{engine,models,types}`) encapsulating strictly the persistence queries required by `CNT-WORKER-INDEXER`: DB health probe, `server_settings` and `repos` lookup, snapshot commit (including `portal_prefix`, `portal_built_at`, `portal_warning`)/lookup/retention pruning (returning unreferenced snapshot keys and trailing-`/` portal prefixes)/object-key inventory/`list_all_portal_prefixes`, coalescing job enqueue (`enqueue_index_job_in_session`), single-row `FOR UPDATE SKIP LOCKED` + per-repo advisory-lock claiming, fenced `(id, worker_id, attempts)` heartbeats and atomic snapshot completion with monotonic `is_latest`, race-free superseding failure/backoff and expired-lease recovery, due-poll repository queries and poll backoff updates, queue stats, and session-level `leader_lock` with connection invalidation on failure. Test-only in-memory fakes reside strictly in `apps/worker-indexer/tests/fakes.py`.

## Public Surface
- `WorkerIndexerRepository`
- `PostgresWorkerIndexerRepository`
