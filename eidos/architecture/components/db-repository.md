---
type: tech/component
id: CMP-DB-REPOSITORY
title: "Factory State Store & PostgreSQL Repository"
container: CNT-FACTORY-DB
status: active
source_path: "src/eidos_factory/db/repository.py"
domain: DOM-ORCHESTRATION
---
# Component: Factory State Store & PostgreSQL Repository

## Responsibility
Provides the `FactoryStateStore` persistence protocol, `PostgresFactoryStateStore` (parameterized `asyncpg`-compatible SQL matching `001_initial_schema.sql` with `pg_advisory_xact_lock` per repository), and `InMemoryFactoryStateStore` for deterministic unit tests.

## Public Surface
- `FactoryStateStore`
- `InMemoryFactoryStateStore`
- `PostgresFactoryStateStore`
- `LockRequest`
- `DeltaLockRecord`
- `LockAcquireResult`
- `TicketRecord`
- `AuditEventRecord`
- `locks_conflict`
