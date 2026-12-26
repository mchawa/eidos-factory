---
type: tech/component
id: CMP-DB-REPOSITORY
title: "Factory State Store & PostgreSQL Repository"
container: CNT-FACTORY-DB
status: active
source_path:
  - "packages/factory-core/src/factory_core/db/types.py"
  - "packages/factory-core/src/factory_core/db/memory_store.py"
  - "packages/factory-core/src/factory_core/db/postgres_store.py"
  - "packages/factory-core/src/factory_core/db/repository.py"
  - "packages/factory-core/src/factory_core/db/seed.py"
domain: DOM-ORCHESTRATION
---
# Component: Factory State Store & PostgreSQL Repository

## Responsibility
Provides the modular `FactoryStateStore` persistence layer split across `types.py`, `memory_store.py`, `postgres_store.py`, `repository.py`, and `seed.py` (embedded starter prompts as Python string constants and idempotent `seed_factory_defaults` — zero runtime `workers/` reads). Covers PostgreSQL 18 settings (`FactorySettingsRecord` and `update_factory_settings` including `DeploymentMode` `'full' | 'index_only'` and `remote_index_config` JSONB), repository CRUD (`RepoRecord`, `register_repo`, and `update_repo` including per-repo `index_enabled`, `index_history_depth`, and `index_max_snapshots` overrides), provider/harness CRUD, HTTP-only MCP servers & versioned agents with immutable `agent_profile_revisions` rollback/audit/compact `pg_notify`, priority `allocation_rules` matching (`match_allocation_rule`), atomic `runtime_leases` concurrency gating (`acquire_runtime_lease`, `heartbeat_runtime_lease`, `release_runtime_lease` using sorted `global -> provider -> agent` advisory locks), `worker_runs` snapshot persistence (`agent_profile_id`, `agent_version`, `mcp_snapshot`), ticket/lock/run/wave/artifact lifecycle, and persistent circuit-breaker state.

## Public Surface
- `DeploymentMode`
- `FactoryStateStore`
- `InMemoryFactoryStateStore`
- `PostgresFactoryStateStore`
- `RepoRecord`
- `FactorySettingsRecord`
- `ProviderConfigRecord`
- `HarnessConfigRecord`
- `McpServerRecord`
- `AgentMcpBinding`
- `AgentProfileRecord`
- `RevisionRecord`
- `AllocationRuleRecord`
- `RuntimeLeaseRecord`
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
- `DEFAULT_STARTER_PROMPTS`
- `FACTORY_EVENTS_CHANNEL`
- `MAX_PG_NOTIFY_BYTES`
- `build_factory_config_snapshot`
- `encode_factory_event`
- `listen_factory_events`
- `locks_conflict`
- `match_allocation_rule`
- `seed_factory_defaults`
- `validate_pg_channel`
