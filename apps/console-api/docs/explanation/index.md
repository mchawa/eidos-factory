# `console-api` Explanation

## Zero imports from `worker` or `index-service`

- `TemporalConsoleController` imports DTOs and workflow/signal string names (`SINGLE_PR_WORKFLOW_NAME`, `APPROVE_SPEC_SIGNAL_NAME`, `DELTA_ARCHIVE_WORKFLOW_NAME`, `WAVE_MERGE_WORKFLOW_NAME`) from `factory_core.contracts.workflows`.
- `HttpBlastRadiusClient` imports `BlastConfidence` and `IndexServiceError` directly from `factory_core.contracts.index` — no `try/except ModuleNotFoundError` shim or dependency on `index-service`.

## Multi-replica consistency

- **Circuit breaker**: `PersistentCircuitBreaker` stores state in PostgreSQL 18 (`circuit_breaker_state`) so tripping or resetting on any replica immediately governs all `console-api` replicas, `intake`, and `worker` wave selection.
- **SSE streaming**: `run_event_listener_bridge` subscribes to PostgreSQL `LISTEN/NOTIFY` on `eidos_factory_events` so live updates fan out across horizontally scaled replicas.
