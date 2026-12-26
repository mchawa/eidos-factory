---
type: tech/container
id: CNT-FACTORY-CONSOLE-WEB
title: "React Router Full-Stack Operator Console"
status: active
container_type: web_app
runtime: "Node 22 / React Router v8 SSR / React 19 / TypeScript"
source_path: "apps/console/app"
domain: DOM-ORCHESTRATION
tier: presentation

contracts:
  provides: []
  consumes:
    - "CTR-FACTORY-CONSOLE-API"
---
# Container: React Router Full-Stack Operator Console

## Architectural Boundary
Standalone full-stack React Router v8 SSR web application (`apps/console/`, default port `3000`, packaged via `apps/console/Dockerfile`) rendering `CLT-FACTORY-CONSOLE` (`SCR-MISSION-CONTROL`, `SCR-APPROVAL-INBOX`, `SCR-TICKETS-QUEUE`, `SCR-TICKET-DETAIL`, `SCR-CONFLICT-GRAPH`, `SCR-WAVE-QUEUE`, `SCR-AUDIT-CONFIG`, `SCR-SETUP-WIZARD`, `SCR-AGENTS-HUB`, `SCR-REMOTE-INDEX`), including `/index` (`SCR-REMOTE-INDEX` — multi-repo Remote Index management, live snapshot status, one-click Rebuild Now and Sync Now, global/per-repo index settings, and copyable developer `eidos/eidos.yaml` `context.index.remote_url` / `context.index.repo_id` / `context.semantic.remote_embed_docs` + `eidos index pull` snippets), `/setup` (`SCR-SETUP-WIZARD` first-boot mode selector choosing **Remote Index Only** `index_only` vs **Full Software Factory** `full`), mode-adapted navigation hiding Temporal/agent queues in `index_only` mode, the `/waves` `WaveMergeWorkflow` trigger action (`POST /v1/waves/run`), `/agents` management hub with revision diff/rollback (`apps/console/app/components/RevisionHistorySheet.tsx`) and allocation simulator (`apps/console/app/components/AllocationSimulator.tsx`), and Auto-default ticket dispatch with `domain_tag`, `labels`, and per-stage overrides. Uses server `loader`s, server `action`s, signed `HttpOnly; SameSite=Strict` cookie sessions, optional reverse-proxy forward-auth guarded by constant-time `CONSOLE_TRUSTED_PROXY_SECRET` (`CONSOLE_TRUSTED_PROXY_HEADER`, default `X-Console-Proxy-Secret`) verification (`INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET`), and authenticated BFF proxies (`/api/events` subscribing to `SSE_MUTATION_EVENTS` including config, `lease_changed`, and `remote_index_updated` SSE mutations, `/api/blast-radius`, `/api/allocations/preview`, `/api/revisions`) so `FACTORY_API_TOKEN` never reaches browser JavaScript (`INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE`).

## Public Surface
- `AllocationSimulator`
- `ConsoleApiClient`
- `RevisionHistorySheet`
- `createConsoleApiClient`
- `createOperatorSessionCookie`
- `destroyOperatorSessionCookie`
- `requireOperatorSession`
- `verifyOperatorToken`
