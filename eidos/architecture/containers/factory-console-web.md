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
Standalone full-stack React Router v8 SSR web application (`apps/console/`, default port `3000`, packaged via `apps/console/Dockerfile`) rendering `CLT-FACTORY-CONSOLE` (`SCR-MISSION-CONTROL`, `SCR-APPROVAL-INBOX`, `SCR-TICKETS-QUEUE`, `SCR-TICKET-DETAIL`, `SCR-CONFLICT-GRAPH`, `SCR-WAVE-QUEUE`, `SCR-AUDIT-CONFIG`), including the `/waves` `WaveMergeWorkflow` trigger action (`POST /v1/waves/run`). Uses server `loader`s, server `action`s, signed `HttpOnly; SameSite=Strict` cookie sessions, optional reverse-proxy forward-auth guarded by constant-time `CONSOLE_TRUSTED_PROXY_SECRET` (`CONSOLE_TRUSTED_PROXY_HEADER`, default `X-Console-Proxy-Secret`) verification (`INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET`), and an authenticated SSE proxy (`/api/events`) so `FACTORY_API_TOKEN` never reaches browser JavaScript (`INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE`).

## Public Surface
- `ConsoleApiClient`
- `createConsoleApiClient`
- `createOperatorSessionCookie`
- `destroyOperatorSessionCookie`
- `requireOperatorSession`
- `verifyOperatorToken`
