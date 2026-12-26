---
type: tech/container
id: CNT-FACTORY-DB
title: "PostgreSQL Operational State & Migrations"
status: active
container_type: database
runtime: "Python 3.14 / PostgreSQL / SQLModel / Alembic / SQLAlchemy asyncio / Psycopg v3 / orjson"
source_path: "packages/factory-core/src/eidos_factory/db"
domain: DOM-ORCHESTRATION
tier: persistence

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE
    title: "Drive Alembic Revisions from Single-Source SQL DDL Files"
    decision: "Wrap migrations/001_initial_schema.sql, migrations/002_approval_index_and_metrics.sql, and migrations/003_staged_artifacts_and_indexes.sql in Alembic revisions 0001 through 0003 executed statement-by-statement over postgresql+psycopg:// (or offline --sql ignoring ambient DATABASE_URL), keeping raw SQL files as the single source of DDL truth and verifying parity against SQLModel.metadata."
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

invariants:
  - id: INV-DB-ALEMBIC-MIGRATIONS
    rule: "Alembic revisions must form a single linear head over migrations/*.sql in parity with SQLModel.metadata, supporting offline PostgreSQL upgrade/downgrade SQL emission, Psycopg v3 URL normalization, statement splitting, and zero stdlib json/PyYAML/asyncpg imports in packages/*/src/eidos_factory/ and apps/*/src/eidos_factory/."
    test_binding: "tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy"
---
# Container: PostgreSQL Operational State & Migrations

## Architectural Boundary
Persistence tier storing mutable operational work-queue state (`tickets`), atomic `DLT-*` / `EXP-*` sequence allocators (`spec_allocations`), cross-PR blast-radius locks (`delta_locks`), execution receipts (`worker_runs`), wave batches (`wave_batches`), shared staged patch/review artifacts (`staged_artifacts`), and audit logs (`audit_events`). Never stores Git living specifications.

Schema migrations are managed by Alembic (`alembic.ini` and `packages/factory-core/src/eidos_factory/db/alembic/env.py`) with `target_metadata = SQLModel.metadata`, running over `postgresql+psycopg://` (Psycopg v3) via `create_postgres_engine` or emitting offline PostgreSQL DDL with `--sql`. Revisions `0001` (`001_initial_schema.sql`), `0002` (`002_approval_index_and_metrics.sql`), and `0003` (`003_staged_artifacts_and_indexes.sql`) execute statement-by-statement via `split_sql_statements` and maintain `alembic_version`. Migration `002` adds the idempotent partial unique index `uq_tickets_awaiting_approval_pr` on `tickets (repo_id, pr_number) WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL` plus readiness metric columns (`gate_passed_at`, `merged_at`, `missed_conflict`, `reverted`). Migration `003` adds `tickets.draft_head_sha`, the `staged_artifacts` table for multi-replica worker patch/review staging, and six FK/concurrency indexes (`idx_staged_artifacts_repo_ticket`, `idx_worker_runs_ticket_id`, `idx_audit_events_ticket_id`, `idx_tickets_parent_ticket_id`, `idx_tickets_repo_state`, `idx_tickets_repo_pr`). `db/repository.py` uses SQLModel models (`packages/factory-core/src/eidos_factory/db/models.py`), `AsyncSession`, PostgreSQL `INSERT ... ON CONFLICT` upserts, per-repository `pg_advisory_xact_lock` on lock acquire and release, and `orjson` JSONB serialization via `create_postgres_engine`.

## Public Surface
- `build_alembic_config`
- `create_postgres_engine`
- `normalize_psycopg_url`
- `run_downgrade`
- `run_upgrade`
- `split_sql_statements`
