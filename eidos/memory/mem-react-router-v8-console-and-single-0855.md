---
type: agent/memory
id: MEM-REACT-ROUTER-V8-CONSOLE-AND-SINGLE-0855
title: React Router v8 console and single-replica console-api gotchas
category: project
status: active
summary: "Use loaderData in Route.MetaFunction, re-check parsed.pathname for // after URL dot-segment collapse, store useRevalidator in a ref for SSE, and keep console-api at 1 replica."
targets:
  entities:
    - CNT-FACTORY-CONSOLE-WEB
    - CMP-CONSOLE-API-APP
  paths:
    - apps/console/app/routes/login.tsx
    - apps/console/app/routes/console-layout.tsx
    - apps/console-api/src/eidos_factory/console_api/app.py
    - deploy/k8s/base/console-api.yaml
verified_at: "2026-12-25"
verified_commit: b8fc5f64198ffc92a3264cea179cbd859eb2b215
---
# Memory: React Router v8 console and single-replica console-api gotchas

## Guidance

1. React Router v8: Route.MetaFunction receives { loaderData } (not { data }); destroySession clears cookies with Expires=Thu, 01 Jan 1970 00:00:00 GMT (not Max-Age=0). 2. Always re-check parsed.pathname.startsWith('//') AFTER new URL(raw, origin) in redirect sanitizers so '/.//evil.com' cannot normalize to '//evil.com'. 3. Store useRevalidator() in a ref inside EventSource useEffect with [] deps to prevent reconnect storms on every revalidation, and unmount modal/drawer components holding useFetcher on close so fetcher.data resets. 4. Keep deploy/k8s/base/console-api.yaml at replicas: 1 (Recreate) until _ManagedCircuitBreaker and _EventBroadcaster are backed by PostgreSQL LISTEN/NOTIFY.

## Why

Caught during React Router v8 SSR console build and adversarial security audit (DLT-2026-011).
