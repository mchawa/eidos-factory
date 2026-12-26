# `index-service` Reference

## Package layout

| Path | Responsibility |
| --- | --- |
| `src/index_service/api/app.py` | Starlette ASGI routes (`/healthz`, `/v1/context`, `/v1/blast-radius`), bearer auth, bounded JSON reader |
| `src/index_service/services/service.py` | `ReadOnlyIndexService`, input validation, concurrency semaphore, `eidos` CLI subprocess execution |
| `src/index_service/__main__.py` | `python -m index_service` CLI entrypoint |
| `tests/` | Localized unit tests (`test_index_service.py`) |

## HTTP endpoints

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/healthz` | None | Liveness probe |
| `POST` | `/v1/context` | Bearer | Proxy read-only `eidos context --tier <tier> --json` |
| `POST` | `/v1/blast-radius` | Bearer | Proxy read-only `eidos index blast-radius --depth <1-3> --json` |

## Shared contracts

`ContextTier`, `BlastConfidence`, and `IndexServiceError` are defined in `factory_core.contracts.index` and re-exported from `index_service` so `console-api` and `worker` never depend on `index-service`.
