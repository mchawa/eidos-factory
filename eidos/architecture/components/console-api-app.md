---
type: tech/component
id: CMP-CONSOLE-API-APP
title: "Console Ops Starlette HTTP & SSE Application"
container: CNT-FACTORY-CONSOLE-API
status: active
source_path: "apps/console-api/src/eidos_factory/console_api/app.py"
domain: DOM-ORCHESTRATION
---
# Component: Console Ops Starlette HTTP & SSE Application

## Responsibility
Implements the fail-closed Bearer-authenticated Starlette ASGI application for operator queries (`overview`, `tickets`, `locks`, `waves`, `metrics/readiness`, `audit-events`, sanitized `config`, `events/stream` SSE), blast-radius previews, and audited mutating controls (`approve-spec`, `cancel`, `retry`, `release-locks`, `flags`, circuit breaker `trip`/`reset`, and `maintenance/archive`).

## Public Surface
- `ArchiveTriggerReceipt`
- `BlastRadiusClient`
- `ConsoleMutationError`
- `ConsoleWorkflowController`
- `DEFAULT_MAX_CONSOLE_BODY_BYTES`
- `HttpBlastRadiusClient`
- `LocalBlastRadiusClient`
- `TemporalConsoleController`
- `build_lock_contention_graph`
- `create_console_api_app`
