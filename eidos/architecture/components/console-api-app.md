---
type: tech/component
id: CMP-CONSOLE-API-APP
title: "Console Ops Starlette HTTP & SSE Application"
container: CNT-FACTORY-CONSOLE-API
status: active
source_path:
  - "apps/console-api/src/eidos_factory/console_api/clients.py"
  - "apps/console-api/src/eidos_factory/console_api/events.py"
  - "apps/console-api/src/eidos_factory/console_api/serializers.py"
  - "apps/console-api/src/eidos_factory/console_api/app.py"
domain: DOM-ORCHESTRATION
---
# Component: Console Ops Starlette HTTP & SSE Application

## Responsibility
Modularized across `clients.py` (`ConsoleMutationError`, `ArchiveTriggerReceipt`, `WaveTriggerReceipt`, `ConsoleWorkflowController`, `TemporalConsoleController`, `BlastConfidence`, `BlastRadiusClient`, `SyncBlastRadiusProvider`, `HttpBlastRadiusClient`, `LocalBlastRadiusClient`), `events.py` (`PersistentCircuitBreaker` backed by PostgreSQL `circuit_breaker_state`, `EventBroadcaster`, `run_event_listener_bridge` consuming PostgreSQL `LISTEN/NOTIFY` across replicas), `serializers.py` (payload serialization, sanitized `factory.yaml` view including holdout configuration, and `build_lock_contention_graph`), and `app.py` (`create_console_api_app` with Starlette `lifespan` event-bridge management). Serves fail-closed Bearer-authenticated operator queries (`overview`, `tickets`, `locks`, `waves`, `metrics/readiness`, `audit-events`, sanitized `config`, `events/stream` SSE), blast-radius previews without a hard `index_service` top-level import, and audited mutating controls (`approve-spec`, `cancel`, `retry`, `release-locks`, `flags`, `waves/run`, circuit breaker `trip`/`reset`, and `maintenance/archive`).

## Public Surface
- `ArchiveTriggerReceipt`
- `BlastConfidence`
- `BlastRadiusClient`
- `ConsoleMutationError`
- `ConsoleWorkflowController`
- `DEFAULT_MAX_CONSOLE_BODY_BYTES`
- `EventBroadcaster`
- `HttpBlastRadiusClient`
- `LocalBlastRadiusClient`
- `PersistentCircuitBreaker`
- `SyncBlastRadiusProvider`
- `TemporalConsoleController`
- `WaveTriggerReceipt`
- `build_lock_contention_graph`
- `create_console_api_app`
- `run_event_listener_bridge`
