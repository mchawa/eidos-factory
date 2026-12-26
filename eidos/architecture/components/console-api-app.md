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
Modularized across `clients.py` (including Temporal-free `IndexOnlyConsoleController` returning `503` on ticket/wave workflow mutations, plus `IndexAdminClient` and `HttpIndexAdminClient` pushing sanitized env-var-referenced config to `index-service` via `PUT /v1/admin/config`), `events.py`, `serializers.py`, `config_routes.py` (PostgreSQL-backed Setup Wizard supporting `deployment_mode='index_only'` without requiring provider/model fields alongside `'full'` mode, settings including `remote_index_config`, `FACTORY_ALLOWED_SECRET_ENVS` allowlist metadata, `FACTORY_MAX_CONCURRENCY_CEILING` caps, repo CRUD with per-repo `index_enabled`/`index_history_depth`/`index_max_snapshots` and automatic `PUT /v1/admin/config` sync, `GET /v1/remote-index`, `PUT /v1/remote-index/settings`, `POST /v1/remote-index/sync`, `POST /v1/remote-index/repos/{repo_id}/rebuild` with audit logging and `remote_index_updated` SSE notifications, provider/harness CRUD, HTTP-only MCP CRUD + revision rollback, agent profile CRUD + revision rollback + live lease utilization, and priority allocation rules + match simulator), and `app.py` (`create_console_api_app` resolving live DB configuration dynamically and keeping `GET /v1/config` backwards-compatible with `x_eidos.protected_paths`). Serves fail-closed Bearer-authenticated operator queries, SSE notifications, blast-radius previews, and audited mutating controls.

## Public Surface
- `ArchiveTriggerReceipt`
- `BlastConfidence`
- `BlastRadiusClient`
- `ConsoleMutationError`
- `ConsoleWorkflowController`
- `DEFAULT_MAX_CONSOLE_BODY_BYTES`
- `EventBroadcaster`
- `HttpBlastRadiusClient`
- `HttpIndexAdminClient`
- `IndexAdminClient`
- `IndexOnlyConsoleController`
- `LocalBlastRadiusClient`
- `PersistentCircuitBreaker`
- `SyncBlastRadiusProvider`
- `TemporalConsoleController`
- `WaveTriggerReceipt`
- `build_lock_contention_graph`
- `create_console_api_app`
- `run_event_listener_bridge`
