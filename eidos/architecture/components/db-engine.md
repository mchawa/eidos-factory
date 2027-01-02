---
type: tech/component
id: CMP-DB-ENGINE
title: "Table-Free Shared PostgreSQL 18 Engine, DTO & Alembic Helpers"
container: CNT-FACTORY-DB
status: active
source_path:
  - "packages/factory-core/src/factory_core/db/types.py"
  - "packages/factory-core/src/factory_core/db/engine.py"
  - "packages/factory-core/src/factory_core/db/alembic_helpers.py"
domain: DOM-REMOTE-INDEXING
---
# Component: Table-Free Shared PostgreSQL 18 Engine, DTO & Alembic Helpers

## Responsibility
Provides the strictly table-free shared PostgreSQL 18 substrate under `eidos-factory-core[db]` consumed by `CNT-API-INDEX` and `CNT-WORKER-INDEXER`:
- `engine.py`: Psycopg v3 URL normalization (`normalize_psycopg_url` rejecting unencoded `@` passwords with `%40` guidance and validating `parsed.port` within `1..65535`), configurable async/sync engine and session factories (`create_async_db_engine`, `create_postgres_engine`, `create_session_factory`, `check_db_health` supporting `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_RECYCLE`, and `DEFAULT_PG_KEEPALIVE_CONNECT_ARGS` libpq TCP keepalives on PostgreSQL URLs), pure parameterized SQL coalescing job enqueue (`enqueue_index_job_in_session` coalescing on `(repo_id, branch)` while validating `branch` and `priority` with zero ORM model coupling), and duck-typed row/mapping-to-DTO mappers (`settings_to_record`, `forge_credential_to_record`, `discovery_source_to_record`, `poll_state_to_record`, `repo_to_record`, `snapshot_to_record`, `job_to_record`, `token_to_record`, `audit_to_record`).
- `alembic_helpers.py`: reusable table-free hardened `redact_dsn_secrets` (`urlsplit`, `make_url`, and query-param password scrubbing), `build_alembic_config`, `run_upgrade`, `run_downgrade`, `run_alembic_env` (wiring isolated per-service `version_table`, `compare_type=True`, `compare_server_default=True`, and sibling `exclude_tables` `include_object` filtering for clean Alembic autogenerate with zero raw `.sql` loaders), and stdlib `argparse` `run_migration_cli`.
- `types.py`: shared frozen domain records (`ServerSettingsRecord` with `portal_enabled`, `ForgeCredentialRecord`, `ForgeCredentialUpsertInput`, `DiscoverySourceRecord` with `credential_profile_id` and `webhook_token_env`, `RepoPollStateRecord` with `branch_heads`, `RepoRecord` with `credential_profile_id`, `tracked_branches` defaulting to `(default_branch,)`, `branch_heads`, `github_app_*`, and nullable `portal_enabled` override, `RepoUpsertInput` with optional `tracked_branches: tuple[str, ...] | None = None` so bulk upserts preserve existing branch patterns when omitted, `credential_profile_id`, `github_app_*`, and nullable `portal_enabled`, `SnapshotCreate` and `SnapshotRecord` with `portal_prefix`, `portal_built_at`, and `portal_warning`, `IndexJobRecord`, `ApiTokenRecord`, `AuditEventRecord`, `QueueStats`), `CredentialInUseError`, `JobStateConflictError`, `POLLER_LEADER_LOCK_KEY`, and validators (including ReDoS-hardened `validate_safe_regex` blocking nullable `{1}` bypasses, repeated nullable groups, possessive quantifiers, and polynomial backtracking).

## Public Surface
- `DEFAULT_DB_MAX_OVERFLOW`
- `DEFAULT_DB_POOL_RECYCLE`
- `DEFAULT_DB_POOL_SIZE`
- `DEFAULT_PG_KEEPALIVE_CONNECT_ARGS`
- `DISCOVERY_LEADER_LOCK_KEY`
- `POLLER_LEADER_LOCK_KEY`
- `VALID_CREDENTIAL_AUTH_KINDS`
- `VALID_CREDENTIAL_FORGES`
- `CredentialAuthKind`
- `CredentialInUseError`
- `ForgeCredentialRecord`
- `ForgeCredentialUpsertInput`
- `ServerSettingsRecord`
- `DiscoverySourceRecord`
- `DiscoverySourceUpsertInput`
- `RepoPollStateRecord`
- `RepoRecord`
- `RepoUpsertInput`
- `SnapshotRecord`
- `SnapshotCreate`
- `IndexJobRecord`
- `ApiTokenRecord`
- `AuditEventRecord`
- `QueueStats`
- `JobStateConflictError`
- `normalize_psycopg_url`
- `create_postgres_engine`
- `create_async_db_engine`
- `create_session_factory`
- `check_db_health`
- `enqueue_index_job_in_session`
- `settings_to_record`
- `forge_credential_to_record`
- `discovery_source_to_record`
- `poll_state_to_record`
- `repo_to_record`
- `snapshot_to_record`
- `job_to_record`
- `token_to_record`
- `audit_to_record`
- `validate_credential_auth_kind`
- `validate_credential_forge`
- `validate_credential_name`
- `validate_discovery_forge`
- `validate_org_or_group`
- `validate_topic_filter`
- `validate_discovery_bounds`
- `validate_safe_regex`
- `compile_safe_regex`
- `build_alembic_config`
- `run_alembic_env`
- `run_upgrade`
- `run_downgrade`
- `run_migration_cli`
- `redact_dsn_secrets`
