---
type: tech/component
id: CMP-DB-REPOSITORY
title: "Factory State Store & PostgreSQL Repository"
container: CNT-FACTORY-DB
status: active
source_path: "packages/factory-core/src/eidos_factory/db/repository.py"
domain: DOM-ORCHESTRATION
---
# Component: Factory State Store & PostgreSQL Repository

## Responsibility
Provides the `FactoryStateStore` persistence protocol (covering repository registration, ticket upsert/Draft-PR/PR-closed lifecycle, `find_waiting_ticket_by_pr` preferring `draft_head_sha`, atomic `allocate_spec_seq` and monotonic `GREATEST` `advance_spec_seq`, worker run & wave batch recording, staged artifact/review persistence, write-lock downgrade-safe `delta_locks` acquisition/release, operator console queries, ticket creation/retry/outcome-flag mutations, and readiness metric sample aggregation), `PostgresFactoryStateStore` (backed by SQLModel table models from `CMP-DB-MODELS`, SQLAlchemy `AsyncSession`, Psycopg v3, `orjson` JSONB serialization, and per-repository `pg_advisory_xact_lock` on both acquire and release), and `InMemoryFactoryStateStore` for deterministic unit tests.

## Public Surface
- `FactoryStateStore`
- `InMemoryFactoryStateStore`
- `PostgresFactoryStateStore`
- `RepoRecord`
- `LockRequest`
- `DeltaLockRecord`
- `LockAcquireResult`
- `TicketRecord`
- `WorkerRunRecord`
- `WaveBatchRecord`
- `AuditEventRecord`
- `locks_conflict`
