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
Exposes the 100% DB-free FastAPI + Pydantic v2 + `orjson` HTTP application (`build_svc_embed_app`, `serve_svc_embed`) and strict Pydantic v2 request/response schemas (`EmbedRequest`, `EmbedResponse`, `HealthResponse`, `ReadyResponse`) implementing `CTR-SVC-EMBED` (`POST /v1/embed`, `GET /healthz`, `GET /readyz`, `GET /metrics`). Enforces fail-closed constant-time Bearer verification against `EMBED_INTERNAL_TOKEN` (`401`), pre-parse streaming `256 KiB` request body cap (`413`), `RequestValidationError` -> `400`, graceful `503`/`504` error mapping, Prometheus telemetry (including single-cardinality `svc_embed_model_sync_status`: `1` synced/disabled, `0` awaiting seed or transient retry, `-1` integrity error, updated on startup, retries, and `/metrics` scrapes), and startup model-cache sync + integrity/seed gate (skipping sync when `EMBED_ENABLED=false`, returning fail-closed `503` on `/readyz` and `/v1/embed` without warming workers when `integrity_error` or `awaiting_seed` is set, and running a bounded background retry loop via `EMBED_MODEL_SYNC_RETRY_SECONDS` to auto-warm workers once a verified manifest appears) + pool warmup/shutdown lifespan hooks.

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
