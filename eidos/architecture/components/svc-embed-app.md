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
Exposes the 100% DB-free FastAPI + Pydantic v2 + `orjson` HTTP application (`build_svc_embed_app`, `serve_svc_embed`) and strict Pydantic v2 request/response schemas (`EmbedRequest`, `EmbedResponse`, `HealthResponse`, `ReadyResponse`) implementing `CTR-SVC-EMBED` (`POST /v1/embed`, `GET /healthz`, `GET /readyz`, `GET /metrics`). Enforces fail-closed constant-time Bearer verification against `EMBED_INTERNAL_TOKEN` (`401`), pre-parse streaming `256 KiB` request body cap (`413`), `RequestValidationError` -> `400`, graceful `503`/`504` error mapping, Prometheus telemetry, and startup model-cache sync + integrity gate (skipping pool warmup and returning `503` on `/readyz` and `/v1/embed` when `integrity_error` is set) + pool warmup/shutdown lifespan hooks.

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
