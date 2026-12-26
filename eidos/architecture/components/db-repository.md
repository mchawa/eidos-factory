---
type: tech/component
id: CMP-DB-REPOSITORY
title: "Factory State Store & PostgreSQL Repository"
container: CNT-FACTORY-DB
status: active
source_path:
  - "packages/factory-core/src/eidos_factory/db/types.py"
  - "packages/factory-core/src/eidos_factory/db/memory_store.py"
  - "packages/factory-core/src/eidos_factory/db/postgres_store.py"
  - "packages/factory-core/src/eidos_factory/db/repository.py"
domain: DOM-ORCHESTRATION
---
# Component: Factory State Store & PostgreSQL Repository

## Responsibility
Provides the modular `FactoryStateStore` persistence layer split across `types.py` (records, protocols, `FACTORY_EVENTS_CHANNEL`, `encode_factory_event`, `validate_pg_channel`), `memory_store.py` (`InMemoryFactoryStateStore` with in-process listener hooks for deterministic unit tests), `postgres_store.py` (`PostgresFactoryStateStore` backed by SQLModel table models from `CMP-DB-MODELS`, SQLAlchemy `AsyncSession`, Psycopg v3, `orjson` JSONB serialization, per-repository `pg_advisory_xact_lock`, shared `circuit_breaker_state` persistence, transactional `pg_notify` event publishing, and `listen_factory_events` async `LISTEN` stream), and the backwards-compatible `repository.py` facade. Covers repository registration, ticket upsert/Draft-PR/PR-closed lifecycle, `find_waiting_ticket_by_pr` preferring `draft_head_sha`, atomic `allocate_spec_seq` and monotonic `GREATEST` `advance_spec_seq`, worker run & wave batch recording/updates (`update_wave_batch`), staged artifact/review persistence, write-lock downgrade-safe `delta_locks` acquisition/release, persistent circuit-breaker state (`get_circuit_breaker`, `set_circuit_breaker`, `is_dispatch_allowed`), operator console queries, ticket creation/retry/outcome-flag mutations, and readiness metric sample aggregation.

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
- `BreakerState`
- `CircuitBreakerRecord`
- `DEFAULT_BREAKER_KEY`
- `FACTORY_EVENTS_CHANNEL`
- `MAX_PG_NOTIFY_BYTES`
- `encode_factory_event`
- `listen_factory_events`
- `locks_conflict`
- `validate_pg_channel`
