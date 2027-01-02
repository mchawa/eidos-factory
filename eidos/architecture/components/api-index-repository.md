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
Service-owned PostgreSQL 18 repository (`ApiIndexRepository` protocol and `PostgresApiIndexRepository` built on `factory_core.db.{engine,types}` and `api_index.db.models`) encapsulating strictly the persistence queries required by `CNT-API-INDEX`: DB health probe (`check_health` verifying all 7 core `API_INDEX_METADATA` tables exist via PostgreSQL `to_regclass` within 2s), `ContextVar`-backed atomic `transaction()` context manager, atomic singleton `server_settings` upsert (including `portal_enabled`), `forge_credentials` CRUD, SQL `count_forge_credentials`, `get_forge_credentials_by_ids`, `get_forge_credential_usage_counts`, and `ON DELETE RESTRICT` `CredentialInUseError` translation, repository CRUD/deterministically sorted `bulk_upsert_repos`/SQL-filtered `list_repos(enabled=..., forge=...)` and exact counts with `tracked_branches` (preserving existing `tracked_branches` on `bulk_upsert_repos` when omitted and auto-syncing single-default repos on `default_branch` change), `get_repo_slugs_by_ids`, optional `credential_profile_id` with in-transaction forge-match validation, optional `github_app_*` references with `CheckViolation` (`23514`) vs `UniqueViolation` (`23505`) vs `ForeignKeyViolation` (`23503`) translation, and nullable `portal_enabled` override / `clear_portal_enabled`, `discovery_sources` CRUD/SQL `count_discovery_sources` (including `credential_profile_id` and `webhook_token_env`) and `request_discovery_source_sync`, consistent SQLSTATE `42P01` (`UndefinedTable`) savepoint handling across all cross-service snapshot/job queries, branch- and schema-scoped snapshot lookup (`get_latest_snapshot(..., branch=..., schema_version=...)`, `get_snapshot_by_sha(..., branch=..., schema_version=...)` preferring `repo.default_branch` on pinned-SHA ties when `branch` is omitted and `is_latest` first, and `list_snapshots(..., branch=..., has_portal=..., limit=...)` clamping `limit` to `[1, 100]` and ordering newest-first), batched `get_branch_latest_snapshots_for_repos`, `get_active_jobs_for_repos`, and `list_snapshots_for_repos(..., branch=..., schema_version=...)` (bounded per repo via `ROW_NUMBER()` with `default_branch` priority after `is_latest`, pre-ranking `exclude_snapshot_ids` filtering, and modal-grouped `CASE` limits preserving `is_latest` rows ordered newest-first), distinct-`repo_id` `count_indexed_repos`, snapshot counts, coalescing `index_jobs` enqueue (delegating to `enqueue_index_job_in_session`), SQL-paginated job listing/`count_jobs`/retry/cancel/queue stats, `api_tokens` + `api_token_repos` CRUD (narrowed SQLSTATE `23505`/`23503`/`23514` `IntegrityError` handling in `create_api_token`), SQL `count_api_tokens`/hash lookup/revocation/debounced `last_used_at`, and SQL-paginated append-only `audit_events` (`list_audit_events(actor=...)`, `count_audit_events`). Test-only in-memory fakes reside strictly in `apps/api-index/tests/fakes.py`.

## Public Surface
- `ApiIndexRepository`
- `PostgresApiIndexRepository`
