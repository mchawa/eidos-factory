---
type: agent/memory
id: MEM-REACT-ROUTER-V8-CONSOLE-AND-SINGLE-0855
title: "React Router v8 Operator Console SSR, SSE, and /healthz gotchas"
category: project
status: active
summary: "Use loaderData in MetaFunction, clear cookies with Expires=epoch, re-check // after URL normalization, subscribe all pg_notify SSE event names in console-layout.tsx, and keep /healthz DB-fault-tolerant."
targets:
  entities:
    - CNT-FACTORY-CONSOLE-WEB
    - CMP-CONSOLE-API-APP
  paths:
    - apps/console/app/routes/login.tsx
    - apps/console/app/routes/console-layout.tsx
    - apps/console-api/src/eidos_factory/console_api/app.py
verified_at: "2026-12-26"
verified_commit: 74c6c072bcc4250a8cdc2bafa902a09dd91d6d71
---
# Memory: React Router v8 Operator Console SSR, SSE, and /healthz gotchas

## Guidance

1. React Router v8: Route.MetaFunction receives { loaderData } (not { data }); destroySession clears cookies with Expires=Thu, 01 Jan 1970 00:00:00 GMT (not Max-Age=0). 2. Always re-check parsed.pathname.startsWith('//') AFTER new URL(raw, origin) in redirect sanitizers so '/.//evil.com' cannot normalize to '//evil.com'. 3. Store useRevalidator() in a ref inside EventSource useEffect with [] deps to prevent reconnect storms on every revalidation, and unmount modal/drawer components holding useFetcher on close so fetcher.data resets. 4. Named EventSource frames never fire onmessage: whenever adding a new PostgreSQL LISTEN/NOTIFY event in postgres_store.py or console_api, add it to SSE_MUTATION_EVENTS in apps/console/app/routes/console-layout.tsx. 5. Keep console-api /healthz resilient to transient PostgreSQL errors (return HTTP 200 with db_ok=false instead of 500) so Kubernetes livenessProbe does not CrashLoop pods during DB failovers.

## Why

Caught during React Router v8 SSR console build (DLT-2026-011) and DLT-2026-013 multi-replica PostgreSQL LISTEN/NOTIFY adversarial audit.
