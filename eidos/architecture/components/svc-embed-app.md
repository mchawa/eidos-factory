---
type: tech/component
id: CMP-SVC-EMBED-APP
title: "DB-Free svc-embed FastAPI HTTP Server & Schemas"
container: CNT-SVC-EMBED
status: active
source_path:
  - "apps/svc-embed/src/svc_embed/api/app.py"
  - "apps/svc-embed/src/svc_embed/api/schemas.py"
domain: DOM-REMOTE-INDEXING
---
# Component: DB-Free svc-embed FastAPI HTTP Server & Schemas

## Responsibility
Exposes the 100% DB-free FastAPI + Pydantic v2 + `orjson` HTTP application (`build_svc_embed_app`, `serve_svc_embed`) and strict Pydantic v2 request/response schemas (`EmbedRequest` with `extra="forbid"` and `<= DEFAULT_MAX_EMBED_BODY_BYTES` UTF-8 JSON payload bound, `EmbedResponse`, `HealthResponse`, `ReadyResponse` including additive `backend: "harrier" | "openai_compat"`) implementing `CTR-SVC-EMBED` (`POST /v1/embed`, `GET /healthz`, `GET /readyz`, `GET /metrics`). Dispatches runtime backend creation from `SvcEmbedSettings` (`EmbeddingWorkerPool` for `EMBED_BACKEND=harrier` vs `OpenAICompatEmbedBackend` for `EMBED_BACKEND=openai_compat`), enforces fail-closed constant-time Bearer verification against `EMBED_INTERNAL_TOKEN` (`401`), pre-parse streaming `256 KiB` request body cap (`413`), `RequestValidationError` -> `400`, graceful `503`/`504` error mapping (propagating `Retry-After` on queue overload or upstream `429`/`503`), Prometheus telemetry (including single-cardinality `svc_embed_model_sync_status`: `1` synced/disabled/`openai_compat` skipped, `0` awaiting seed or transient retry, `-1` integrity error, updated on startup, retries, and `/metrics` scrapes), and backend-aware lifespan startup/shutdown hooks: skipping S3/RustFS `sync_model_cache_from_store` completely when `EMBED_ENABLED=false` or `EMBED_BACKEND=openai_compat`; in `harrier` mode running initial model sync + `pool.start()` inside a supervised background `asyncio.Task` so Uvicorn binds `:8082` and `GET /healthz` returns `200` immediately while `/readyz` and `/v1/embed` return fail-closed `503` until sync + warmup complete (or when `integrity_error`/`awaiting_seed` is set), retrying transient/awaiting-seed states with bounded exponential backoff + Equal Jitter up to `DEFAULT_MODEL_SYNC_RETRY_MAX_SECONDS` (`60s`), and cleanly cancelling background tasks plus stopping/closing the pool on shutdown.

## Public Surface
- `build_svc_embed_app`
- `serve_svc_embed`
- `EmbedRequest`
- `EmbedResponse`
- `HealthResponse`
- `ReadyResponse`
- `INTERNAL_TOKEN_ENV`
- `SERVICE_NAME`
- `DEFAULT_MAX_EMBED_BODY_BYTES`
