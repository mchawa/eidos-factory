---
type: tech/container
id: CNT-FACTORY-CONSOLE-API
title: "Control-Plane Operator Console API"
status: active
container_type: service
runtime: "Python 3.14 / Starlette / Uvicorn / orjson"
source_path: "apps/console-api/src/console_api"
domain: DOM-ORCHESTRATION
tier: presentation

contracts:
  provides:
    - "CTR-FACTORY-CONSOLE-API"
  consumes:
    - "CTR-FACTORY-INDEX-API"

decisions:
  - id: DEC-CONSOLE-SEPARATE-OPS-API
    title: "Run Console Ops API Separately From External Forge Webhook Intake"
    decision: "Expose operator read queries, SSE live updates, and mutating lifecycle controls from a dedicated Starlette service (eidos-factory serve-console-api on port 8082) separate from CNT-FACTORY-INTAKE (port 8080)."
    rationale: "Keeps external GitHub/GitLab webhook attack surface isolated from operator inspection and control actions while reusing Python SQLModel persistence, Ramp Gate metrics, and Temporal client logic without duplication."
    rejected_alternatives:
      - option: "Merge console read/control endpoints into CNT-FACTORY-INTAKE"
        reason_rejected: "Broadens the attack surface of the internet-facing webhook ingress container."
      - option: "Connect React Router directly to PostgreSQL and Temporal"
        reason_rejected: "Duplicates SQLModel lock/metric semantics, Temporal workflow signaling, and ForgeBroker logic across Python and TypeScript."
---
# Container: Control-Plane Operator Console API

## Architectural Boundary
Dedicated presentation-tier ASGI service (`eidos-factory serve-console-api`, default port `8082`, supporting `--mode full` and Temporal-optional `--mode index-only` via `IndexOnlyConsoleController`) serving Bearer-authenticated (`FACTORY_API_TOKEN`) read aggregations, multi-replica PostgreSQL `LISTEN/NOTIFY`-bridged Server-Sent Events (`/v1/events/stream` via `EventBroadcaster`), Setup Wizard (`/v1/setup/status`, `/v1/setup/complete` with `deployment_mode`), settings (`/v1/settings`), secret allowlist metadata (`/v1/secrets/allowed`), CRUD for repos (`/v1/repos`), providers (`/v1/providers`), harnesses (`/v1/harnesses`), HTTP-only MCP servers (`/v1/mcps` + revisions/rollback), versioned agent profiles (`/v1/agents` + revisions/rollback/utilization), allocation rules (`/v1/allocations` + preview), Remote Index management (`/v1/remote-index`, `/v1/remote-index/settings`, `/v1/remote-index/sync`, `/v1/remote-index/repos/{repo_id}/rebuild` syncing sanitized PostgreSQL repo and `remote_index_config` changes to DB-free `CNT-FACTORY-INDEX-SERVICE` via `IndexAdminClient` / `HttpIndexAdminClient` calling `PUT /v1/admin/config`), blast-radius previews (decoupled from `index_service` via `SyncBlastRadiusProvider`), and audited mutating operator controls to `CNT-FACTORY-CONSOLE-WEB`. Supports multi-replica Kubernetes `RollingUpdate` deployments and contains zero LLM SDKs (`POL-ZERO-LLM-SDKS`).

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
