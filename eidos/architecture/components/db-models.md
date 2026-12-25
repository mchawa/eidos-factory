---
type: tech/component
id: CMP-DB-MODELS
title: "SQLModel PostgreSQL Table Models"
container: CNT-FACTORY-DB
status: active
source_path: "src/eidos_factory/db/models.py"
domain: DOM-ORCHESTRATION
---
# Component: SQLModel PostgreSQL Table Models

## Responsibility
Declares typed SQLModel table definitions (`table=True`) mirroring the PostgreSQL schema managed by Alembic revisions `0001` and `0002`, keeping `SQLModel.metadata` synchronized with `migrations/*.sql` for typed queries and `alembic revision --autogenerate`.

## Key Responsibilities & Collaborators
- **Primary Role**: Defines `Repo`, `SpecAllocation`, `Ticket`, `DeltaLock`, `WorkerRun`, `WaveBatch`, and `AuditEvent` with explicit PostgreSQL column types (`BigInteger`, `ARRAY(BigInteger)`, `JSONB`, `DateTime(timezone=True)`), check constraints, unique constraints, and partial indexes (`uq_tickets_awaiting_approval_pr`, `idx_delta_locks_active`).
- **Collaborators**: Imported by `CMP-DB-REPOSITORY` (`src/eidos_factory/db/repository.py`), `src/eidos_factory/db/alembic/env.py` (`target_metadata`), and `serve-intake` (`src/eidos_factory/cli.py`).

## Public Surface
- `Repo`
- `SpecAllocation`
- `Ticket`
- `DeltaLock`
- `WorkerRun`
- `WaveBatch`
- `AuditEvent`

## Design Constraints & Operational Notes
- Schema DDL remains single-sourced in `migrations/001_initial_schema.sql` and `migrations/002_approval_index_and_metrics.sql`; `tests/test_migrations.py` enforces table, column, and partial-index parity with `SQLModel.metadata`.
