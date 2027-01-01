---
type: tech/component
id: CMP-API-INDEX-REPOSITORY
title: "api-index PostgreSQL Repository"
container: CNT-API-INDEX
status: active
source_path:
  - "apps/api-index/src/api_index/repositories/protocol.py"
  - "apps/api-index/src/api_index/repositories/postgres.py"
domain: DOM-REMOTE-INDEXING
---
# Component: api-index PostgreSQL Repository

## Responsibility
Service-owned PostgreSQL 18 repository (`ApiIndexRepository` protocol and `PostgresApiIndexRepository` built on `factory_core.db.{engine,models,types}`) encapsulating strictly the persistence queries required by `CNT-API-INDEX`: DB health probe, atomic singleton `server_settings` upsert, repository CRUD/bulk upsert/pagination counts, batched snapshot lookup/counts (including `get_latest_snapshot` with optional `schema_version` filtering and `list_snapshots_for_repos` bounded per repo via `ROW_NUMBER()` with pre-ranking `exclude_snapshot_ids` filtering and modal-grouped `CASE` limits preserving `is_latest` rows ordered newest-first), coalescing `index_jobs` enqueue (delegating to `enqueue_index_job_in_session`), job listing/retry/cancel/queue stats, `api_tokens` + `api_token_repos` CRUD/hash lookup/revocation/debounced `last_used_at`, and append-only `audit_events`. Test-only in-memory fakes reside strictly in `apps/api-index/tests/fakes.py`.

## Public Surface
- `ApiIndexRepository`
- `PostgresApiIndexRepository`
