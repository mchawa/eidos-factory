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
  - "apps/api-index/src/api_index/services/portal.py"
domain: DOM-REMOTE-INDEXING
---
# Component: Stateless api-index FastAPI App, Schemas & Embed Proxy

## Responsibility
Implements the layered stateless `api-index` FastAPI + Pydantic v2 + `orjson` application across `config/settings.py` (frozen Pydantic v2 `ApiIndexSettings` including `portal_signing_secret`/`portal_ticket_ttl_seconds`, `load_api_index_settings_from_env`), `api/` (`build_api_index_app`, `build_api_index_runtime_from_env`, `serve_api_index`, strict Pydantic v2 request/response schemas in `api/schemas.py`, `APIRouter`s `build_client_router`, `build_webhook_router`, `build_admin_router`, and pre-parse streaming body caps), `services/embed_proxy.py` (`EmbedProxyClient` forwarding `POST /v1/embed` to `CNT-SVC-EMBED` using strictly `EMBED_INTERNAL_TOKEN`, never leaking client Bearer tokens), and `services/portal.py` (`PortalTicketSigner`, raw-path traversal checks, allowlisted MIME types, immutable cache headers, and CSP `sandbox allow-scripts` isolation). Runs with zero `git`, zero `eidos` CLI, and zero ONNX dependencies.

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
- `PortalTicket`
- `PortalTicketError`
- `PortalTicketSigner`
- `build_portal_csp`
- `build_portal_headers`
- `check_raw_portal_path`
- `effective_portal_enabled`
- `EmbedRequest`
- `EmbedResponse`
- `HealthResponse`
- `PortalTicketRequest`
- `ReadyResponse`
- `RepoCreateRequest`
- `RepoBulkItem`
- `RepoBulkRequest`
- `RepoUpdateRequest`
- `RebuildRequest`
- `CancelJobRequest`
- `TokenCreateRequest`
- `SettingsUpdateRequest`
- `format_validation_error`
- `build_client_router`
- `build_webhook_router`
- `build_admin_router`
