---
type: tech/component
id: CMP-DB-MODELS
title: "SQLModel PostgreSQL Table Models"
container: CNT-FACTORY-DB
status: active
source_path: "packages/factory-core/src/factory_core/db/models.py"
domain: DOM-ORCHESTRATION
---
# Component: SQLModel PostgreSQL Table Models

## Responsibility
Declares typed SQLModel table definitions (`table=True`) mirroring the PostgreSQL schema managed by Alembic revisions `0001` through `0004`, keeping `SQLModel.metadata` synchronized with `migrations/*.sql` for typed queries and `alembic revision --autogenerate`.

## Key Responsibilities & Collaborators
- **Primary Role**: Defines `Repo`, `SpecAllocation`, `Ticket` (including `draft_head_sha`), `DeltaLock`, `WorkerRun`, `WaveBatch`, `AuditEvent`, `StagedArtifact`, and `CircuitBreakerState` with explicit PostgreSQL column types (`BigInteger`, `ARRAY(BigInteger)`, `JSONB`, `DateTime(timezone=True)`), check constraints, unique constraints, and partial/concurrency indexes (`uq_tickets_awaiting_approval_pr`, `idx_delta_locks_active`, `idx_tickets_repo_state`, `idx_tickets_parent_ticket_id`, `idx_tickets_repo_pr`, `idx_worker_runs_ticket_id`, `idx_audit_events_ticket_id`, `idx_staged_artifacts_repo_ticket`).
- **Collaborators**: Imported by `CMP-DB-REPOSITORY` (`packages/factory-core/src/factory_core/db/postgres_store.py`), `packages/factory-core/src/factory_core/db/alembic/env.py` (`target_metadata`), and `serve-intake` (`packages/factory-core/src/factory_core/cli.py`).

## Public Surface
- `Repo`
- `SpecAllocation`
- `Ticket`
- `DeltaLock`
- `WorkerRun`
- `WaveBatch`
- `AuditEvent`
- `StagedArtifact`
- `CircuitBreakerState`

## Design Constraints & Operational Notes
- Schema DDL remains single-sourced in `migrations/001_initial_schema.sql`, `migrations/002_approval_index_and_metrics.sql`, `migrations/003_staged_artifacts_and_indexes.sql`, and `migrations/004_circuit_breaker_state.sql`; `packages/factory-core/tests/test_migrations.py` enforces table, column, constraint, and index parity with `SQLModel.metadata`.
