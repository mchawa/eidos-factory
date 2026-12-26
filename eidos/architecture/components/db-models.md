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
Declares typed SQLModel table definitions (`table=True`) mirroring the PostgreSQL schema managed by Alembic revisions `0001` through `0006`, keeping `SQLModel.metadata` synchronized with `migrations/*.sql` (including `migrations/006_remote_index_config.sql` adding `deployment_mode` and `remote_index_config` on `FactorySettings`, and `index_enabled`, `index_history_depth`, and `index_max_snapshots` on `Repo`) for typed queries and `alembic revision --autogenerate`.

## Key Responsibilities & Collaborators
- **Primary Role**: Defines `Repo` (including `index_enabled`, `index_history_depth`, `index_max_snapshots`), `SpecAllocation`, `Ticket`, `DeltaLock`, `WorkerRun`, `WaveBatch`, `AuditEvent`, `StagedArtifact`, `CircuitBreakerState`, `FactorySettings` (including `deployment_mode`, `remote_index_config`), `ProviderConfigRow`, `HarnessConfigRow`, `McpServer`, `AgentProfile`, `AgentProfileRevision`, `AgentProfileMcp`, `AllocationRule`, and `RuntimeLease` with explicit PostgreSQL column types, check constraints, unique constraints, and indexes.
- **Collaborators**: Imported by `CMP-DB-REPOSITORY` (`packages/factory-core/src/factory_core/db/postgres_store.py`) and `packages/factory-core/src/factory_core/db/alembic/env.py` (`target_metadata`).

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
- `FactorySettings`
- `ProviderConfigRow`
- `HarnessConfigRow`
- `McpServer`
- `AgentProfile`
- `AgentProfileRevision`
- `AgentProfileMcp`
- `AllocationRule`
- `RuntimeLease`

## Design Constraints & Operational Notes
- Schema DDL remains single-sourced in `migrations/001_initial_schema.sql` through `migrations/006_remote_index_config.sql`; `packages/factory-core/tests/test_migrations.py` enforces table, column, constraint, and index parity with `SQLModel.metadata`.
