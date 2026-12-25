---
type: tech/container
id: CNT-FACTORY-DB
title: "PostgreSQL Operational State & Migrations"
status: active
container_type: database
runtime: "Python 3.14 / PostgreSQL / Alembic / SQLAlchemy asyncio / asyncpg / orjson"
source_path: "src/eidos_factory/db"
domain: DOM-ORCHESTRATION
tier: persistence

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE
    title: "Drive Alembic Revisions from Single-Source SQL DDL Files"
    decision: "Wrap migrations/001_initial_schema.sql and migrations/002_approval_index_and_metrics.sql in Alembic revisions 0001 and 0002 executed statement-by-statement over postgresql+asyncpg:// (or offline --sql), keeping raw SQL files as the single source of DDL truth."
    rationale: "Provides versioned upgrade/downgrade tracking via alembic_version without duplicating PostgreSQL-specific DDL (partial unique indexes, TIMESTAMPTZ, JSONB, BIGINT[]) in ORM metadata or risking asyncpg multi-statement execution failures."
    rejected_alternatives:
      - option: "Raw psql execution via /docker-entrypoint-initdb.d/"
        reason_rejected: "Only runs on empty data directories and lacks revision tracking, downgrade scripts, and upgrade orchestration across existing deployments."
      - option: "Duplicate DDL in SQLAlchemy ORM table definitions"
        reason_rejected: "Creates two divergent sources of truth for schema constraints and requires rewriting exact PostgreSQL-native DDL."

invariants:
  - id: INV-DB-ALEMBIC-MIGRATIONS
    rule: "Alembic revisions must form a single linear head over migrations/*.sql supporting offline PostgreSQL upgrade/downgrade SQL emission, asyncpg URL normalization, statement splitting, and zero stdlib json/PyYAML imports in src/eidos_factory/."
    test_binding: "tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy"
---
# Container: PostgreSQL Operational State & Migrations

## Architectural Boundary
Persistence tier storing mutable operational work-queue state (`tickets`), atomic `DLT-*` / `EXP-*` sequence allocators (`spec_allocations`), cross-PR blast-radius locks (`delta_locks`), execution receipts (`worker_runs`), wave batches (`wave_batches`), and audit logs (`audit_events`). Never stores Git living specifications.

Schema migrations are managed by Alembic (`alembic.ini` and `src/eidos_factory/db/alembic/env.py`) running over `postgresql+asyncpg://` via `SQLAlchemy[asyncio]` or emitting offline PostgreSQL DDL with `--sql`. Revisions `0001` (`001_initial_schema.sql`) and `0002` (`002_approval_index_and_metrics.sql`) execute statement-by-statement via `split_sql_statements` and maintain `alembic_version`. Migration `002` adds the idempotent partial unique index `uq_tickets_awaiting_approval_pr` on `tickets (repo_id, pr_number) WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL` plus readiness metric columns (`gate_passed_at`, `merged_at`, `missed_conflict`, `reverted`). `db/repository.py` serializes audit event payloads with `orjson` and retains deterministic `ORDER BY updated_at DESC, id DESC` tie-breaking as defense-in-depth for pre-`002` databases.

## Public Surface
- `build_alembic_config`
- `normalize_asyncpg_url`
- `run_downgrade`
- `run_upgrade`
- `split_sql_statements`
