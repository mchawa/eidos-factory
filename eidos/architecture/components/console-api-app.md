---
type: tech/component
id: CMP-CONSOLE-API-APP
title: "Console Ops Starlette HTTP & SSE Application"
container: CNT-FACTORY-CONSOLE-API
status: active
source_path:
  - "apps/console-api/src/console_api/services/clients.py"
  - "apps/console-api/src/console_api/services/events.py"
  - "apps/console-api/src/console_api/api/serializers.py"
  - "apps/console-api/src/console_api/api/config_routes.py"
  - "apps/console-api/src/console_api/api/app.py"
domain: DOM-ORCHESTRATION
---
# Component: Console Ops Starlette HTTP & SSE Application

## Responsibility
Modularized across `clients.py`, `events.py`, `serializers.py`, `config_routes.py` (PostgreSQL-backed Setup Wizard, settings, `FACTORY_ALLOWED_SECRET_ENVS` allowlist metadata, `FACTORY_MAX_CONCURRENCY_CEILING` caps, repo/provider/harness CRUD, HTTP-only MCP CRUD + revision rollback, agent profile CRUD + revision rollback + live lease utilization, and priority allocation rules + match simulator), and `app.py` (`create_console_api_app` resolving live DB configuration dynamically and keeping `GET /v1/config` backwards-compatible with `x_eidos.protected_paths`). Serves fail-closed Bearer-authenticated operator queries, SSE notifications, blast-radius previews, and audited mutating controls.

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
