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
Implements the layered stateless `api-index` FastAPI + Pydantic v2 + `orjson` application across `config/settings.py` (frozen Pydantic v2 `ApiIndexSettings` including `portal_signing_secret`/`portal_ticket_ttl_seconds`, `load_api_index_settings_from_env`), `api/` (`build_api_index_app`, `build_api_index_runtime_from_env`, `serve_api_index`, strict Pydantic v2 request/response schemas in `api/schemas.py` including `tracked_branches` pattern validation, `PortalTicketRequest` with optional `branch` and `sha` accepting `"latest"`, `ForgeCredentialCreateRequest`/`ForgeCredentialUpdateRequest`, `credential_profile_id`, and `webhook_token_env` validation, `APIRouter`s `build_client_router` with optional `?branch=`/`X-Eidos-Branch`, `branch_snapshots` with `has_portal`, read-only `GET /v1/repos/{repo_id}/snapshots` via `serialize_snapshot_history_item` omitting internal object keys and `portal_prefix`, `?branch=`/`?sha=` on `GET /v1/repos/{repo_id}/portal*` preserving validated query parameters on trailing-slash `302` redirects, `HEAD` portal metadata short-circuit via `head_object`, and repo/`effective_portal_enabled` checks prior to root redirects while keeping `GET /v1/repos` 100% free of credential/profile fields, `build_webhook_router` matching `tracked_branches`, `build_admin_router` providing `/v1/admin/credentials*` CRUD with `409` on duplicate name / `CredentialInUseError`, surfacing `auth_mode`, `credential_profile_*`, `webhook_token_env`, `tracked_branches`, `branch_snapshots`, backward-compatible `active_job`, and page-scoped `active_jobs`, returning `400` on invalid `tracked_branches`, profile mismatches, or exclusivity conflicts, and enqueuing exact tracked branches plus `default_branch` when matched by glob-only patterns on `trigger_rebuild`, and pre-parse streaming body caps), `services/embed_proxy.py` (`EmbedProxyClient` forwarding `POST /v1/embed` to `CNT-SVC-EMBED` using strictly `EMBED_INTERNAL_TOKEN`, never leaking client Bearer tokens), and `services/portal.py` (`PortalTicketSigner`, `PortalTicketLogFilter`/`install_portal_access_log_filter` redacting `/v1/portal/<ticket>` in `uvicorn.access`, raw-path traversal checks, allowlisted MIME types, immutable cache headers, proxy/`public_api_url`-aware `resolve_portal_csp_origin`, and CSP `sandbox allow-scripts` isolation). Runs with zero `git`, zero `eidos` CLI, and zero ONNX dependencies.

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
- `PortalTicketLogFilter`
- `PortalTicketSigner`
- `build_portal_csp`
- `build_portal_headers`
- `check_raw_portal_path`
- `effective_portal_enabled`
- `install_portal_access_log_filter`
- `redact_portal_ticket_in_text`
- `resolve_portal_csp_origin`
- `resolve_safe_origin_from_url`
- `resolve_safe_request_origin`
- `EmbedRequest`
- `EmbedResponse`
- `ForgeCredentialCreateRequest`
- `ForgeCredentialUpdateRequest`
- `HealthResponse`
- `PortalTicketRequest`
- `ReadyResponse`
- `RepoCreateRequest`
- `RepoBulkItem`
- `RepoBulkRequest`
- `RepoUpdateRequest`
- `RetainedSnapshotSummary`
- `RebuildRequest`
- `CancelJobRequest`
- `DiscoverySourceCreateRequest`
- `DiscoverySourceUpdateRequest`
- `TokenCreateRequest`
- `SettingsUpdateRequest`
- `format_validation_error`
- `serialize_discovery_source`
- `serialize_forge_credential`
- `serialize_snapshot_history_item`
- `build_client_router`
- `build_webhook_router`
- `build_admin_router`
