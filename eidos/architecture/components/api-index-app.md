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
Implements the layered stateless `api-index` FastAPI + Pydantic v2 + `orjson` application across `config/settings.py` (frozen Pydantic v2 `ApiIndexSettings` including `portal_signing_secret`/`portal_ticket_ttl_seconds` and opt-in `trust_proxy_headers` via `API_INDEX_TRUST_PROXY_HEADERS` defaulting to `False`, `load_api_index_settings_from_env`), `api/` (`build_api_index_app` with HTTP method allowlist normalization in `_metrics_middleware`, `build_api_index_runtime_from_env`, `serve_api_index`, strict Pydantic v2 request/response schemas in `api/schemas.py` rejecting NUL bytes across admin strings, validating `public_api_url` port `1..65535`, `tracked_branches` pattern validation, `PortalTicketRequest` with optional `branch` and `sha` accepting `"latest"`, `ForgeCredentialCreateRequest`/`ForgeCredentialUpdateRequest`, `credential_profile_id`, and `webhook_token_env` validation, `APIRouter`s `build_client_router` emitting `Cache-Control: private, max-age=31536000, immutable` and `Vary: Authorization` on authenticated snapshots, fetching untruncated per-branch `branch_snapshots`, filtering `404` `available_snapshots` by requested `branch`/`schema_version`, clamping portal ticket `exp` to issuing token `expires_at`, deduplicating `get_effective_settings()` on `POST /v1/embed`, read-only `GET /v1/repos/{repo_id}/snapshots` via `serialize_snapshot_history_item` omitting internal object keys and `portal_prefix`, `?branch=`/`?sha=` on `GET/HEAD /v1/repos/{repo_id}/portal*` preserving validated query parameters on trailing-slash `302` redirects, `HEAD` portal metadata short-circuit via `head_object`, and repo/`effective_portal_enabled` checks prior to root redirects while keeping `GET /v1/repos` 100% free of credential/profile fields, `build_webhook_router` performing pre-auth header and slug validation with uniform `401`, bounded delivery-ID dedup via `WebhookDeliveryCache`, already-indexed SHA short-circuit, concurrent-delete `200 ignored`, and `tracked_branches` matching, `build_admin_router` probing `_check_db()` before `/v1/admin/overview` DB queries, pushing SQL filtering/pagination/exact `COUNT(*)` across all 6 admin list endpoints with zero 10k truncation, wrapping mutations/enqueues/audit atomically in `transaction()` while logging only `model_fields_set` in `audit_events.details.fields`, mapping concurrent-delete `KeyError` -> `404`, providing `/v1/admin/credentials*` CRUD with `409` on duplicate name / `CredentialInUseError`, surfacing `discovery_source_id`, `auth_mode`, `credential_profile_*`, `webhook_token_env`, `tracked_branches`, `branch_snapshots`, backward-compatible `active_job`, and page-scoped `active_jobs`, returning `400` on invalid `tracked_branches`, NUL bytes, profile mismatches, or exclusivity conflicts, and enqueuing exact tracked branches plus `default_branch` when matched by glob-only patterns on `trigger_rebuild`, and pre-parse streaming body caps), `services/embed_proxy.py` (`EmbedProxyClient` with `trust_env=False` forwarding `POST /v1/embed` to `CNT-SVC-EMBED` using strictly `EMBED_INTERNAL_TOKEN` and sanitizing client-facing `503`/`504`/health errors), and `services/portal.py` (`PortalTicketSigner` validating self-describing `portals/{slug_part}--{id}/{sha}[-{build_id}]` and legacy `portals/repo-{id}/{sha}[-{build_id}]` prefixes via `validate_portal_prefix`, clamping `exp` to `max_expires_at`, and raising `PortalTicketConfigurationError` -> `503` when neither `PORTAL_SIGNING_SECRET` nor `ADMIN_API_TOKEN` is set, `PortalTicketLogFilter`/`install_portal_access_log_filter` redacting `/v1/portal/<ticket>` in `uvicorn.access`, raw-path traversal checks, allowlisted MIME types, immutable cache headers, opt-in `trust_proxy_headers` / `public_api_url`-aware `resolve_portal_csp_origin`, and CSP `sandbox allow-scripts` isolation). Runs with zero `git`, zero `eidos` CLI, and zero ONNX dependencies.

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
- `PortalTicketConfigurationError`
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
