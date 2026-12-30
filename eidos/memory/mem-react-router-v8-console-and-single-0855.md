---
type: agent/memory
id: MEM-REACT-ROUTER-V8-CONSOLE-AND-SINGLE-0855
title: React Router v8 Web Console SSR and /healthz gotchas
category: project
status: active
summary: "Use loaderData in MetaFunction, clear cookies with Expires=epoch, re-check // after URL normalization, and keep /healthz DB-fault-tolerant."
targets:
  entities:
    - CNT-WEB-CONSOLE
    - CMP-API-INDEX-APP
  paths:
    - apps/web-console/app/routes/login.tsx
    - apps/web-console/app/lib/session.server.ts
    - apps/web-console/app/config/env.server.ts
    - apps/api-index/src/api_index/api/app.py
verified_at: "2026-12-30"
verified_commit: 64ab986b7f3002846aed119d847e6a53d7301ccb
---
# Memory: React Router v8 Web Console SSR and /healthz gotchas

## Guidance

1. React Router v8: Route.MetaFunction receives { loaderData } (not { data }); clear cookies with Expires=Thu, 01 Jan 1970 00:00:00 GMT (not Max-Age=0). 2. Always re-check parsed.pathname.startsWith('//') AFTER new URL(raw, origin) in redirect sanitizers so '/.//evil.com' cannot normalize to '//evil.com'. 3. Keep api-index and web-console /healthz resilient to transient PostgreSQL errors (return HTTP 200) so Kubernetes livenessProbe does not CrashLoop pods during DB failovers.

## Why

Caught during React Router v8 SSR console build (DLT-2026-011) and DLT-2026-013 multi-replica PostgreSQL LISTEN/NOTIFY adversarial audit.
