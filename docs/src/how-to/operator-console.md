# Operate the Factory Console

The **Eidos Factory Operator Console** (`apps/console/`, `CNT-FACTORY-CONSOLE-WEB`) is a separate full-stack React Router SSR web application backed by the dedicated Python Console Ops API (`eidos-factory serve-console-api`, `CNT-FACTORY-CONSOLE-API`).

## Architecture & Security Separation

- **Separate from `intake`**: External GitHub/GitLab webhook traffic stays isolated on `intake` (`:8080`). Operator telemetry, SSE streams, and lifecycle mutations run on `console-api` (`:8082`), reachable only by `console` (`:3000`) under the base Kubernetes `NetworkPolicy`.
- **Zero browser token exposure (`INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE`, `INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET`)**: Operators sign in at `/login` with `FACTORY_API_TOKEN` and an operator handle (or behind a reverse proxy setting `CONSOLE_TRUSTED_USER_HEADER`, e.g. `X-Forwarded-User`). When using reverse-proxy forward-auth, set `CONSOLE_TRUSTED_PROXY_SECRET` (checked in constant time against `CONSOLE_TRUSTED_PROXY_HEADER`, default `X-Console-Proxy-Secret`) so direct/spoofed requests missing the proxy secret fail closed. The React Router server verifies the token in constant time and issues a signed `HttpOnly; SameSite=Strict` cookie containing only the operator handle.
- **Full audit trail (`INV-CONSOLE-MUTATION-AUDIT-LOG`)**: Every mutating action (including `POST /v1/waves/run`) records an append-only row in PostgreSQL `audit_events` attributed to the signed-in operator.
- **Multi-replica `console-api` breaker & SSE (`INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE`, `INV-CONSOLE-SSE-PG-NOTIFY`)**: The base Kubernetes `console-api` Deployment runs with `replicas: 2` (`RollingUpdate` strategy). Circuit-breaker state persists in PostgreSQL `circuit_breaker_state` (enforced across `console-api`, `intake`, and `WaveMergeWorkflow`) and operational events fan out across all replicas via PostgreSQL `LISTEN/NOTIFY` (`eidos_factory_events`).

## Screens & Mutating Controls

| Screen | Route | Capabilities & Mutating Controls |
| :--- | :--- | :--- |
| **Setup Wizard** | `/setup` | First-boot onboarding selecting **Remote Index Only** (`index_only`, skipping LLM provider/model and redirecting to `/index`) or **Full Software Factory** (`full`), plus first repository registration. |
| **Remote Index** | `/index` | Multi-repo remote index management (`SCR-REMOTE-INDEX`): global/per-repo `enable_embeddings`, `history_depth`, `max_snapshots`, `poll_interval_seconds`, live snapshot table, one-click **Rebuild Now** & **Sync Now**, and copyable developer `eidos/eidos.yaml` + `eidos index pull` snippets. |
| **Mission Control** | `/` | 14-state pipeline funnel, Phase 4 concurrency ramp ladder (`5 -> 25 -> 100 -> 500 -> 1,000`), 4 core readiness metrics, per-provider semaphore gauges, **Trip / Reset Wave Circuit Breaker**, and **Trigger `DeltaArchiveWorkflow`**. |
| **Spec Approval Inbox** | `/approvals` | Triage queue of `awaiting_spec_approval` Draft PRs sorted by wait age, SHA-256 contract hash verification, active lock collision warnings, Forge PR deep links, **Approve Spec (`/approve-spec`)**, and **Cancel Ticket**. |
| **Tickets Queue** | `/tickets` | Virtualized 1,000+ row ticket queue with search/state/track filters, inline **Retry** / **Cancel**, and slide-over **Dispatch Ticket** drawer with live **Blast-Radius & Lock Collision Preview**. |
| **Ticket Inspector** | `/tickets/:id` | Lifecycle stepper, contract metadata, parent/child lineage, `worker_runs` receipts, `delta_locks`, scoped `audit_events`, plus **Approve Spec**, **Cancel**, **Retry**, **Force Release Locks**, and **Save Metric Flags (`missed_conflict` / `reverted`)**. |
| **Conflict Graph** | `/locks` | Interactive SVG contention topology (`holding -> scope_key -> waiting`), hot-entity contention leaderboard, and **Force Release Locks** overrides. |
| **Wave Merge Queue** | `/waves` | Paginated active and historical `wave_batches` with **Trigger Wave Merge** (`WaveMergeWorkflow` via `POST /v1/waves/run`) and interactive binary-bisection tree visualization isolating failing culprits from clean PRs. |
| **Audit & Config** | `/audit` | Filterable `audit_events` stream, sanitized PostgreSQL-backed config inspector (env-var names only, zero secret values), and archive maintenance trigger. |

## Running Locally (Development)

```bash
# 1. Start the dedicated Python Console Ops API (port 8082; add `--mode index-only` to run without Temporal)
export DATABASE_URL="postgresql://eidos:<password>@127.0.0.1:5432/eidos_factory"
export FACTORY_API_TOKEN="replace-with-random-bearer-token"
uv run eidos-factory serve-console-api \
  --index-service-url http://127.0.0.1:8081 \
  --port 8082

# 2. Start the React Router SSR Console (port 3000 / Vite dev server)
cd apps/console
pnpm install --frozen-lockfile
CONSOLE_API_URL="http://127.0.0.1:8082" \
FACTORY_API_TOKEN="replace-with-random-bearer-token" \
CONSOLE_SESSION_SECRET="replace-with-32-char-random-session-secret" \
CONSOLE_COOKIE_SECURE="false" \
pnpm run dev
```

## Verification Commands

```bash
cd apps/console
pnpm run typecheck
pnpm run test
pnpm run build
```
