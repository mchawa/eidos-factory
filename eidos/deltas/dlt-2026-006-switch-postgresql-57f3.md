---
type: delta/mutation
id: DLT-2026-006-SWITCH-POSTGRESQL-57F3
title: "Switch PostgreSQL layer to SQLModel and Psycopg v3"
status: applied
intent:
  kind: enabler
  motivation: "Standardize persistence and Alembic online migrations on SQLModel table models and Psycopg v3 (SQLAlchemy 2.1's default PostgreSQL driver) with orjson JSONB serialization, removing asyncpg."
mutations:
  - operation: add
    target: CMP-DB-MODELS
    details: "Introduce SQLModel table models (Repo, SpecAllocation, Ticket, DeltaLock, WorkerRun, WaveBatch, AuditEvent) in src/eidos_factory/db/models.py mirroring migrations 001 + 002."
    expect:
      frontmatter:
        container: "CNT-FACTORY-DB"
        source_path: "src/eidos_factory/db/models.py"
      body:
        contains:
          - "SpecAllocation"
          - "DeltaLock"
          - "AuditEvent"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Rewrite PostgresFactoryStateStore on SQLModel models, AsyncSession, Psycopg v3, and orjson JSONB codec; remove DBConnection and DBPool."
    expect:
      body:
        contains:
          - "SQLModel"
          - "Psycopg v3"
        not_contains:
          - "DBConnection"
          - "DBPool"
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Replace asyncpg with SQLModel + Psycopg v3, add create_postgres_engine and normalize_psycopg_url, record DEC-DB-SQLMODEL-PSYCOPG3, and update INV-DB-ALEMBIC-MIGRATIONS."
    expect:
      frontmatter:
        runtime: "Python 3.14 / PostgreSQL / SQLModel / Alembic / SQLAlchemy asyncio / Psycopg v3 / orjson"
        decisions.id:
          - "DEC-DB-SQLMODEL-PSYCOPG3"
      body:
        contains:
          - "create_postgres_engine"
          - "normalize_psycopg_url"
        not_contains:
          - "normalize_asyncpg_url"
  - operation: modify
    target: INV-DB-ALEMBIC-MIGRATIONS
    details: "Extend INV-DB-ALEMBIC-MIGRATIONS to enforce SQLModel.metadata parity, Psycopg v3 URL normalization, and zero asyncpg imports."
    expect:
      frontmatter:
        rule: "SQLModel"
        test_binding: "tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.6.1 and switch db-upgrade driver wording from postgresql+asyncpg:// to postgresql+psycopg://."
    expect:
      frontmatter:
        version: "0.6.1"
      body:
        contains:
          - "postgresql+psycopg://"
        not_contains:
          - "postgresql+asyncpg://"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Update Technical Profile to replace asyncpg with sqlmodel and psycopg[binary]."
    expect:
      body:
        contains:
          - "sqlmodel"
          - "psycopg[binary]"
        not_contains:
          - "asyncpg"
vcs:
  branch: main
  base_commit: 3be56203519d5206d924d650652be9db706d1370
---
# SpecDelta: Switch PostgreSQL layer to SQLModel and Psycopg v3

## Problem Statement
`eidos-factory` used `asyncpg` with raw `$1`/`$2` SQL queries and had no typed SQLModel table definitions matching the PostgreSQL schema managed by Alembic.

## Proposed Specification Changes
- Add `sqlmodel>=0.0.50` (MIT) and `psycopg[binary]>=3.2.0` (`LGPL-3.0-only`); remove `asyncpg`.
- Introduce `CMP-DB-MODELS` (`src/eidos_factory/db/models.py`) defining `Repo`, `SpecAllocation`, `Ticket`, `DeltaLock`, `WorkerRun`, `WaveBatch`, and `AuditEvent` matching migrations `001` and `002`.
- Add `create_postgres_engine` (Psycopg v3 + `orjson` JSONB serializer/deserializer) and `normalize_psycopg_url` (replacing `normalize_asyncpg_url`) in `src/eidos_factory/db/migrate.py`; bind `target_metadata = SQLModel.metadata` in `src/eidos_factory/db/alembic/env.py`.
- Rewrite `PostgresFactoryStateStore` in `src/eidos_factory/db/repository.py` on SQLModel models, `AsyncSession`, PostgreSQL `pg_insert(...).on_conflict_do_update(...)`, and SQLAlchemy `select`/`update` statements; update `serve-intake`, `serve-worker`, and `db-upgrade` in `src/eidos_factory/cli.py`.
- Note license change transparently: `psycopg` / `psycopg-binary` are `LGPL-3.0-only` (replacing Apache-2.0 `asyncpg`).

## Implementation Plan
1. **Dependencies**: Add `sqlmodel>=0.0.50` and `psycopg[binary]>=3.2.0`, remove `asyncpg`, update `uv.lock` (`covered via CNT-FACTORY-DB` and `INV-DB-ALEMBIC-MIGRATIONS`).
2. **Models, Engine & Alembic**: Create `src/eidos_factory/db/models.py` (`CMP-DB-MODELS`), update `src/eidos_factory/db/migrate.py`, `src/eidos_factory/db/alembic/env.py`, and `src/eidos_factory/db/__init__.py`.
3. **Repository & CLI**: Update `src/eidos_factory/db/repository.py` (`CMP-DB-REPOSITORY`) and `src/eidos_factory/cli.py` (`serve-intake`, `serve-worker`, `db-upgrade`; `covered via CTR-FACTORY-CLI`).
4. **Tests, Specs & Verification**: Update `tests/test_db_repository.py`, `tests/test_cli.py`, and `tests/test_migrations.py` (including SQLModel-to-SQL parity check and zero `asyncpg` imports); run `ruff`, `ty`, `pytest --cov`, `typos`, `uv lock --check`, `eidos delta verify`, `eidos drift`, adversarial diff review, apply `DLT-2026-006`, commit, push, and verify green CI.

## Non-Goals
- No modification to `mchawa/eidos`.
- No change to `InMemoryFactoryStateStore` or `FactoryStateStore` protocol methods.
- No live PostgreSQL execution claim in this environment.
