---
type: tech/component
id: CMP-API-INDEX-APP
title: "Stateless api-index FastAPI App, Schemas & Embed Proxy"
container: CNT-API-INDEX
status: active
source_path:
  - "apps/api-index/src/api_index/config/settings.py"
  - "apps/api-index/src/api_index/api/app.py"
  - "apps/api-index/src/api_index/api/schemas.py"
  - "apps/api-index/src/api_index/api/routes_client.py"
  - "apps/api-index/src/api_index/api/routes_webhooks.py"
  - "apps/api-index/src/api_index/api/routes_admin.py"
  - "apps/api-index/src/api_index/services/embed_proxy.py"
domain: DOM-REMOTE-INDEXING
---
# Component: Stateless api-index FastAPI App, Schemas & Embed Proxy

## Responsibility
Implements the layered stateless `api-index` FastAPI + Pydantic v2 + `orjson` application across `config/settings.py` (frozen Pydantic v2 `ApiIndexSettings`, `load_api_index_settings_from_env`), `api/` (`build_api_index_app`, `build_api_index_runtime_from_env`, `serve_api_index`, strict Pydantic v2 request/response schemas in `api/schemas.py` including `tracked_branches` pattern validation, `APIRouter`s `build_client_router` with optional `?branch=`/`X-Eidos-Branch` and `branch_snapshots`, `build_webhook_router` matching `tracked_branches`, `build_admin_router` surfacing `tracked_branches`, `branch_snapshots`, backward-compatible `active_job`, and page-scoped `active_jobs`, returning `400` on invalid `tracked_branches`, and enqueuing exact tracked branches plus `default_branch` when matched by glob-only patterns on `trigger_rebuild`, and pre-parse streaming body caps), and `services/embed_proxy.py` (`EmbedProxyClient` forwarding `POST /v1/embed` to `CNT-SVC-EMBED` using strictly `EMBED_INTERNAL_TOKEN`, never leaking client Bearer tokens). Runs with zero `git`, zero `eidos` CLI, and zero ONNX dependencies.

## Public Surface
- `ApiIndexSettings`
- `load_api_index_settings_from_env`
- `build_api_index_app`
- `build_api_index_runtime_from_env`
- `serve_api_index`
- `ApiIndexRuntime`
- `ApiIndexMetrics`
- `EmbedProxyClient`
- `EmbedProxyError`
- `EmbedHealthStatus`
- `EmbedRequest`
- `EmbedResponse`
- `HealthResponse`
- `ReadyResponse`
- `RepoCreateRequest`
- `RepoBulkItem`
- `RepoBulkRequest`
- `RepoUpdateRequest`
- `RetainedSnapshotSummary`
- `RebuildRequest`
- `CancelJobRequest`
- `TokenCreateRequest`
- `SettingsUpdateRequest`
- `format_validation_error`
- `build_client_router`
- `build_webhook_router`
- `build_admin_router`
