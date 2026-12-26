---
type: tech/container
id: CNT-FACTORY-DB
title: "PostgreSQL Operational State & Migrations"
status: active
container_type: database
runtime: "Python 3.14 / PostgreSQL / SQLModel / Alembic / SQLAlchemy asyncio / Psycopg v3 / orjson"
source_path: "packages/factory-core/src/factory_core/db"
domain: DOM-ORCHESTRATION
tier: persistence

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE
    title: "Drive Alembic Revisions from Single-Source SQL DDL Files"
    decision: "Wrap migrations/001_initial_schema.sql, migrations/002_approval_index_and_metrics.sql, migrations/003_staged_artifacts_and_indexes.sql, migrations/004_circuit_breaker_state.sql, migrations/005_db_config_agents_mcps.sql, and migrations/006_remote_index_config.sql in Alembic revisions 0001 through 0006 executed statement-by-statement over postgresql+psycopg:// (or offline --sql ignoring ambient DATABASE_URL), keeping raw SQL files as the single source of DDL truth and verifying parity against SQLModel.metadata."
    rationale: "Provides versioned upgrade/downgrade tracking via alembic_version without diverging PostgreSQL-specific DDL (partial unique indexes, TIMESTAMPTZ, JSONB, BIGINT[]) between SQL files and SQLModel models."
    rejected_alternatives:
      - option: "Raw psql execution via /docker-entrypoint-initdb.d/"
        reason_rejected: "Only runs on empty data directories and lacks revision tracking, downgrade scripts, and upgrade orchestration across existing deployments."
      - option: "Generate initial revisions directly from ORM metadata without SQL parity test"
        reason_rejected: "Risks subtle drift on PostgreSQL partial unique indexes and check constraints."
  - id: DEC-DB-SQLMODEL-PSYCOPG3
    title: "Use SQLModel Table Models and Psycopg v3 with orjson JSONB Codec"
    decision: "Standardize runtime persistence and Alembic online execution on SQLModel models, SQLAlchemy AsyncEngine, and Psycopg v3 (psycopg[binary], LGPL-3.0-only) with orjson configured as the engine JSONB serializer/deserializer."
    rationale: "Unifies Pydantic validation and PostgreSQL table schemas under SQLModel, aligns with SQLAlchemy 2.1's default PostgreSQL driver (Psycopg v3), and routes JSONB encoding/decoding through orjson."
    rejected_alternatives:
      - option: "Keep asyncpg alongside SQLAlchemy"
        reason_rejected: "Requires raw $1/$2 SQL divergence from SQLModel and a separate non-default PostgreSQL driver."
  - id: DEC-DB-SHARED-BREAKER-AND-PG-NOTIFY
    title: "Persist Circuit-Breaker State in PostgreSQL and Fan Out SSE Events via LISTEN/NOTIFY"
    decision: "Store shared wave circuit-breaker state in PostgreSQL table circuit_breaker_state (migration 0004 / CircuitBreakerState) and publish bounded (<7,500-byte) operational notifications via SELECT pg_notify('eidos_factory_events', ...) inside mutating transactions, consumed across console-api replicas via Psycopg v3 LISTEN/NOTIFY (listen_factory_events)."
    rationale: "Enables multi-replica RollingUpdate console-api deployments and guarantees operator breaker trips enforce dispatch gating across intake, worker, and every console-api replica without adding Redis or Kafka infrastructure."
    rejected_alternatives:
      - option: "Introduce Redis Pub/Sub and Redis key storage for circuit-breaker state"
        reason_rejected: "Adds a new stateful dependency to the control-plane deployment topology when PostgreSQL already provides transactional durability and native LISTEN/NOTIFY fan-out."
      - option: "Keep circuit-breaker state and SSE queues in console-api process memory"
        reason_rejected: "Pins console-api to a single Recreate replica, loses breaker state on pod restart, and leaves intake and worker blind to operator trips."

invariants:
  - id: INV-DB-ALEMBIC-MIGRATIONS
    rule: "Alembic revisions must form a single linear head over migrations/*.sql in parity with SQLModel.metadata, supporting offline PostgreSQL upgrade/downgrade SQL emission, Psycopg v3 URL normalization, statement splitting, and zero stdlib json/PyYAML/asyncpg imports in packages/*/src/ and apps/*/src/."
    test_binding: "packages/factory-core/tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy"
---
# Container: PostgreSQL Operational State & Migrations

## Architectural Boundary
Persistence tier storing mutable operational work-queue state (`tickets`), atomic `DLT-*` / `EXP-*` sequence allocators (`spec_allocations`), cross-PR blast-radius locks (`delta_locks`), execution receipts (`worker_runs`), wave batches (`wave_batches`), shared staged patch/review artifacts (`staged_artifacts`), shared circuit-breaker state (`circuit_breaker_state`), and audit logs (`audit_events`). Never stores Git living specifications.

Schema migrations are managed by Alembic (`packages/factory-core/alembic.ini` and `packages/factory-core/src/factory_core/db/alembic/env.py`) with `target_metadata = SQLModel.metadata`, running over `postgresql+psycopg://` (Psycopg v3) via `create_postgres_engine` or emitting offline PostgreSQL DDL with `--sql`. Revisions `0001` (`001_initial_schema.sql`), `0002` (`002_approval_index_and_metrics.sql`), `0003` (`003_staged_artifacts_and_indexes.sql`), `0004` (`004_circuit_breaker_state.sql`), `0005` (`005_db_config_agents_mcps.sql`), and `0006` (`006_remote_index_config.sql`) execute statement-by-statement via `split_sql_statements` and maintain `alembic_version`. Migration `0005` promotes PostgreSQL 18 to the single source of truth for factory configuration with `factory_settings`, extended `repos` credential env refs, `provider_configs`, `harness_configs`, `mcp_servers`, `agent_profiles`, `agent_profile_revisions`, `agent_profile_mcps`, `allocation_rules`, `runtime_leases`, and extended `worker_runs` snapshot columns, paired with idempotent first-boot seeding in `packages/factory-core/src/factory_core/db/seed.py`. Migration `0006` (`migrations/006_remote_index_config.sql`, Alembic revision `0006_remote_index_config.py`) adds `factory_settings.deployment_mode` (`'full' | 'index_only'`), `factory_settings.remote_index_config` JSONB, and per-repository overrides `repos.index_enabled`, `repos.index_history_depth`, and `repos.index_max_snapshots`. Migration `002` adds the idempotent partial unique index `uq_tickets_awaiting_approval_pr` on `tickets (repo_id, pr_number) WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL` plus readiness metric columns (`gate_passed_at`, `merged_at`, `missed_conflict`, `reverted`). Migration `003` adds `tickets.draft_head_sha`, the `staged_artifacts` table for multi-replica worker patch/review staging, and six FK/concurrency indexes (`idx_staged_artifacts_repo_ticket`, `idx_worker_runs_ticket_id`, `idx_audit_events_ticket_id`, `idx_tickets_parent_ticket_id`, `idx_tickets_repo_state`, `idx_tickets_repo_pr`). Migration `004` adds `circuit_breaker_state` for cross-service breaker persistence across `console-api`, `intake`, and `worker`. The persistence store (`packages/factory-core/src/factory_core/db/{types,memory_store,postgres_store,repository,seed}.py`) uses SQLModel models (`packages/factory-core/src/factory_core/db/models.py`), `AsyncSession`, PostgreSQL `INSERT ... ON CONFLICT` upserts, per-repository `pg_advisory_xact_lock` on lock acquire and release, transactional compact `pg_notify` event emission, `listen_factory_events` Psycopg v3 `LISTEN` streaming, and `orjson` JSONB serialization via `create_postgres_engine`.

## Public Surface
- `ALL_TICKET_STATES`
- `CircuitBreakerRecord`
- `CircuitBreakerState`
- `DeploymentMode`
- `FACTORY_EVENTS_CHANNEL`
- `ForgeKind`
- `LockOperation`
- `LockScopeKind`
- `LockState`
- `RETRYABLE_TICKET_STATES`
- `SpecPrefix`
- `TicketMode`
- `TicketState`
- `WRITE_LOCK_OPERATIONS`
- `WaveBatchState`
- `WorkerStage`
- `build_alembic_config`
- `create_postgres_engine`
- `encode_factory_event`
- `listen_factory_events`
- `normalize_psycopg_url`
- `run_downgrade`
- `run_upgrade`
- `seed_factory_defaults`
- `split_sql_statements`
- `validate_pg_channel`
