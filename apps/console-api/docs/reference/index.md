# `console-api` Reference

## Package layout

| Path | Responsibility |
| --- | --- |
| `src/console_api/api/app.py` | Starlette ASGI routes (`/healthz`, `/v1/*`, `/v1/events/stream`) |
| `src/console_api/api/serializers.py` | JSON serialization, auth/actor parsing, lock contention graph builder |
| `src/console_api/api/openapi.yaml` | OpenAPI contract |
| `src/console_api/services/clients.py` | `TemporalConsoleController`, `HttpBlastRadiusClient`, `LocalBlastRadiusClient` |
| `src/console_api/services/events.py` | `EventBroadcaster`, `PersistentCircuitBreaker`, PostgreSQL `LISTEN/NOTIFY` bridge |
| `src/console_api/__main__.py` | `python -m console_api` CLI entrypoint |
| `tests/` | Localized unit tests (`test_console_api.py`) |

## Key endpoints

- **Reads**: `GET /healthz`, `/v1/overview`, `/v1/config`, `/v1/metrics/readiness`, `/v1/tickets`, `/v1/tickets/{id}`, `/v1/locks`, `/v1/waves`, `/v1/circuit-breaker`, `/v1/audit-events`, `/v1/events/stream` (SSE).
- **Mutations (audited)**: `POST /v1/tickets`, `/v1/tickets/{id}/{approve-spec,cancel,retry,release-locks,flags}`, `/v1/waves/run`, `/v1/blast-radius`, `/v1/circuit-breaker/{trip,reset}`, `/v1/maintenance/archive`.
