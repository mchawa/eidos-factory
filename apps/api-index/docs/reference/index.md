# Reference (`api-index`)

## HTTP endpoints (`CTR-API-INDEX`)

The OpenAPI 3.1 contract lives at `apps/api-index/openapi.yaml`.

### Probes & telemetry

| Method & Path | Auth | Behavior |
| :--- | :--- | :--- |
| `GET /healthz` | None | Always returns `200` liveness JSON with zero database or storage calls. |
| `GET /readyz` | None | Returns `200` when PostgreSQL and `SnapshotStore` are healthy (even if optional `svc-embed` is degraded); `503` otherwise. |
| `GET /metrics` | None | Prometheus text exposition (`eidos_api_http_*`, `eidos_api_snapshot_downloads_total`, `eidos_api_embed_requests_total`, `eidos_api_webhooks_total`). |

### Client endpoints (`read` or `admin` Bearer token)

| Method & Path | Behavior |
| :--- | :--- |
| `GET /v1/repos` | Lists enabled repositories authorized by the token (`all_repos` or `selected_repos` join) with `tracked_branches`, default-branch `latest_snapshot`, untruncated per-branch `branch_snapshots` (each nested snapshot object carries `has_portal`, `portal_prefix`, `portal_built_at`, and `portal_warning` — not top-level sibling fields on the repository item), and bounded newest-first `available_snapshots` (deduplicated per `(commit_sha, schema_version)`). |
| `GET /v1/repos/{repo_id}/index-snapshot?sha=latest\|<hex>&branch=<name>&encoding=zstd\|gzip&schema_version=<ver>` | Enforces repo scope (`403`), defaults omitted `branch` strictly to `repo.default_branch` for `sha=latest` and prefers `repo.default_branch` on ties for pinned `sha`, evaluates `If-None-Match` (`304`) first, optionally redirects (`302`, `Cache-Control: private, no-store`), or streams compressed snapshot (`200`, `Content-Length`, `Cache-Control: private, max-age=31536000, immutable` on pinned SHAs or `no-cache` on `latest`). Emits `Vary: Authorization`, `ETag`, `X-Eidos-Branch`, and all `X-Eidos-*` headers on `200`, `302`, and `304`. All `404` responses emit `Cache-Control: no-store`; snapshot-miss `404` responses include `available_snapshots` filtered by requested `branch`/`schema_version` (omitted for missing/disabled repos; excludes the requested snapshot row when its backing artifact is missing on direct stream requests). Rejects non-GET writes (`405`). |
| `GET /v1/repos/{repo_id}/snapshots?branch=<name>&has_portal=true\|false&limit=<1..100>` | Enforces repo scope before lookup (`403`, `404` on missing/disabled repo, `Cache-Control: no-store`) and returns newest-first retained snapshots (`has_portal`, `portal_built_at`, `portal_warning`) while omitting internal `portal_prefix` and object-storage keys (default `limit=25`). |
| `POST /v1/repos/{repo_id}/portal/ticket` | Enforces repo scope (`403`) and live `effective_portal_enabled` (`404`), accepts optional `{"branch": "<name>", "sha": "latest\|<hex>"}`, returns `branch`, `commit_sha`, and `portal_built_at`, clamps `exp` to issuing token expiry, fails closed `503` when signing secrets are unset, and mints a short-lived HMAC-SHA256 viewing ticket pinned to `(repo_id, portal_prefix, expires_at)` (`Cache-Control: no-store`). |
| `GET`/`HEAD` `/v1/repos/{repo_id}/portal` | Enforces repo scope (`403`), validates optional `?branch=`/`?sha=` (`400`), checks live repo/`effective_portal_enabled` (`404`), then redirects `302` to `/v1/repos/{repo_id}/portal/` preserving validated query parameters. |
| `GET`/`HEAD` `/v1/repos/{repo_id}/portal/{asset_path}` | Validates optional `?branch=`/`?sha=` (`400`), raw path traversal (`400`), and MIME allowlist (`404`), short-circuits `HEAD` via `head_object`, and streams static portal assets with CSP `sandbox allow-scripts` (HTML, honoring `server_settings.public_api_url` or opt-in `API_INDEX_TRUST_PROXY_HEADERS=true` proxy headers) or strict `sandbox` + `X-Frame-Options: DENY` (SVG). |
| `GET`/`HEAD` `/v1/portal/{ticket}` & `/v1/portal/{ticket}/{asset_path}` | Cookie-free capability-ticket portal routes verifying constant-time HMAC-SHA256 signatures (`401`), ignoring query-param branch/SHA overrides, checking live repo/portal enablement (`404`), serving assets with CSP sandbox isolation, and redacting tickets to `/v1/portal/[REDACTED]` in `uvicorn.access` logs. |
| `POST /v1/embed` | Authenticates token -> per-token rate limit (`429` + `Retry-After`) -> `256 KiB` cap (`413`) -> forwards to `{EMBED_SERVICE_URL}/v1/embed` with `EMBED_INTERNAL_TOKEN`. |

### Push webhooks (`1 MiB` body cap)

| Method & Path | Verification |
| :--- | :--- |
| `POST /webhooks/github` | Validates `webhook_secret_env` against denylist + `ALLOWED_SECRET_ENVS`, verifies `X-Hub-Signature-256` (`401`), ignores untracked branches/tags/deletions (`200`), coalesces tracked-branch pushes (`repo.tracked_branches`) into `index_jobs` per `(repo_id, branch)` (`202`). |
| `POST /webhooks/gitlab` | Validates `webhook_secret_env` against denylist + `ALLOWED_SECRET_ENVS`, verifies `X-Gitlab-Token` (`401`), ignores untracked branches/tags/deletions (`200`), coalesces tracked-branch pushes (`repo.tracked_branches`) into `index_jobs` per `(repo_id, branch)` (`202`). |

### Admin endpoints (`/v1/admin/*`, `admin` role only, audited)

- `GET /v1/admin/overview`
- `GET /v1/admin/repos` (includes `tracked_branches`, `branch_snapshots`, `active_job`, page-scoped `active_jobs`, and `auth_mode` / `credential_profile_*` summary), `POST /v1/admin/repos`, `POST /v1/admin/repos/bulk` (up to 500 repos; omitting `tracked_branches` preserves existing patterns on update), `GET/PATCH/DELETE /v1/admin/repos/{repo_id}` (supports `credential_profile_id` and tri-state `portal_enabled`), `POST /v1/admin/repos/{repo_id}/rebuild` (`202`, optional `branch`/`sha`/`priority`)
- `GET /v1/admin/credentials`, `POST /v1/admin/credentials`, `GET/PATCH/DELETE /v1/admin/credentials/{credential_id}` (`409` on duplicate name or when in use by repos/discovery sources)
- `GET /v1/admin/jobs`, `GET /v1/admin/jobs/{job_id}`, `POST /v1/admin/jobs/{job_id}/retry` (`202`), `POST /v1/admin/jobs/{job_id}/cancel` (`200`)
- `GET /v1/admin/tokens`, `POST /v1/admin/tokens` (`201` reveal-once `plaintext_token`; rejects `admin` + `selected_repos` with `400`), `DELETE /v1/admin/tokens/{token_id}`
- `GET /v1/admin/settings`, `PUT /v1/admin/settings` (supports global `portal_enabled`)
- `GET /v1/admin/discovery-sources`, `POST /v1/admin/discovery-sources`, `GET/PATCH/DELETE /v1/admin/discovery-sources/{source_id}` (supports `credential_profile_id` and `webhook_token_env`), `POST /v1/admin/discovery-sources/{source_id}/sync` (`202`)
- `GET /v1/admin/audit`

## Environment variables (`apps/api-index/config/.env.example`)

- `DATABASE_URL` — PostgreSQL 18 DSN (required), plus optional `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_RECYCLE`
- `STORAGE_BACKEND`, `S3_ENDPOINT_URL`, `S3_PUBLIC_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_SESSION_TOKEN`, `S3_FORCE_PATH_STYLE`, `S3_AUTO_CREATE_BUCKET`, `S3_TIMEOUT_SECONDS`, `SNAPSHOT_LOCAL_DIR`
- `ADMIN_API_TOKEN` — optional bootstrap admin Bearer token
- `PORTAL_SIGNING_SECRET` — optional HMAC-SHA256 secret signing `/v1/portal/{ticket}` capabilities (falls back to HMAC-SHA256 subkey derived from `ADMIN_API_TOKEN`; fails closed `503` if neither is set; mounted strictly on `api-index`)
- `PORTAL_TICKET_TTL_SECONDS` — default signed portal ticket lifetime in seconds (`60..86400`, default `3600`)
- `EMBED_SERVICE_URL`, `EMBED_INTERNAL_TOKEN`, `EMBED_PROXY_TIMEOUT_SECONDS` (default `35.0`, fallback `EMBED_REQUEST_TIMEOUT_SECONDS`), `EMBED_HEALTH_TIMEOUT_SECONDS`
- `ALLOWED_SECRET_ENVS` — optional comma-separated allowlist for repository, credential-profile & discovery-source `token_env` / `webhook_token_env` / `webhook_secret_env` / `github_app_private_key_env`
- `ALLOWED_SECRET_FILE_DIRS` — optional comma-separated allowlist of absolute secret mount directories for `github_app_private_key_file`
- `GITHUB_WEBHOOK_SECRET`, `GITLAB_WEBHOOK_TOKEN` — default fallback webhook secret env vars
- `API_INDEX_ALLOW_PRIVATE_CLONE_HOSTS`, `API_INDEX_ALLOW_LOOPBACK_CLONE_HOSTS`, `API_INDEX_TRUST_PROXY_HEADERS` (default `false`), `API_INDEX_READYZ_PROBE_TIMEOUT_SECONDS`, `API_INDEX_READYZ_EMBED_TIMEOUT_SECONDS`
- `LOG_LEVEL` — structured JSON log level (default `INFO`)

## Package layout & Python exports (`api_index`)

- `apps/api-index/openapi.yaml`: OpenAPI 3.1 HTTP contract (`CTR-API-INDEX` v1.3.0, 32 paths / 47 operations)
- `apps/api-index/alembic/`: service-owned Alembic environment (`alembic.ini` with `script_location = %(here)s/migrations` and `version_table = alembic_version_api_index`, plus `migrations/{env.py,script.py.mako,versions/{0001_initial.py,0002_add_github_app_auth.py,0003_add_repo_tracked_branches.py,0004_add_portal_enabled.py,0005_discovery_sources.py,0006_forge_credentials.py}}` autogenerated from `API_INDEX_METADATA`) managing `server_settings`, `forge_credentials`, `repos`, `discovery_sources`, `api_tokens`, `api_token_repos`, and `audit_events`
- `apps/api-index/scripts/`: executable POSIX operational scripts (`migrate.sh` with bounded retry + conditional S3 bucket bootstrap honoring `S3_AUTO_CREATE_BUCKET`, and `makemigrations.sh` wrapping `alembic revision --autogenerate`)
- `api_index.config` (`settings.py`): Pydantic v2 `ApiIndexSettings` (including `portal_signing_secret`, `portal_ticket_ttl_seconds`, and opt-in `trust_proxy_headers`), `load_api_index_settings_from_env`
- `api_index.db` (`models.py`, `seed.py`, `migrate.py`): isolated `API_INDEX_METADATA`, 7 owned SQLModel tables (`ServerSettings`, `ForgeCredential`, `Repo`, `DiscoverySource`, `ApiToken`, `ApiTokenRepo`, `AuditEvent`), metadata-free Core table refs (`snapshots_table` including `portal_prefix`, `portal_built_at`, `portal_warning`, `index_jobs_table`, `repo_poll_state_table` without `branch_heads` for safe rolling upgrades), `seed_server_defaults`, and `python -m api_index.db.migrate`
- `api_index.repositories` (`protocol.py`, `postgres.py`): `ApiIndexRepository`, `PostgresApiIndexRepository` (built on `factory_core.db.engine` + `api_index.db.models`, including `to_regclass` health probes, atomic `transaction()`, SQL-pushed filtering/pagination/exact `COUNT(*)` across all 6 admin list endpoints, `forge_credentials` CRUD & usage counts, `discovery_sources` CRUD, `request_discovery_source_sync`, and batched `get_branch_latest_snapshots_for_repos`, `list_snapshots_for_repos`, and `get_active_jobs_for_repos`)
- `api_index.api` (`app.py`, `schemas.py`, `routes_client.py`, `routes_admin.py`, `routes_webhooks.py`): FastAPI `build_api_index_app`, `build_api_index_runtime_from_env`, `serve_api_index`, `build_client_router`, `build_admin_router`, `build_webhook_router`, `ApiIndexRuntime`, `ApiIndexMetrics`, `OrjsonResponse`, `serialize_forge_credential`, and Pydantic v2 schemas (`EmbedRequest`, `EmbedResponse`, `RetainedSnapshotSummary`, `PortalTicketRequest`, `ForgeCredentialCreateRequest`, `ForgeCredentialUpdateRequest`, `RepoCreateRequest`, `RepoUpdateRequest`, `RepoBulkItem`, `RepoBulkRequest`, `RebuildRequest`, `CancelJobRequest`, `TokenCreateRequest`, `SettingsUpdateRequest`, `DiscoverySourceCreateRequest`, `DiscoverySourceUpdateRequest`, `HealthResponse`, `ReadyResponse`)
- `api_index.services` (`auth.py`, `webhooks.py`, `embed_proxy.py`, `portal.py`): `TokenAuthenticator`, `AuthenticatedPrincipal`, `AuthError`, `TokenRateLimiter`, `generate_api_token`, `hash_api_token`, `PushEvent`, `WebhookDeliveryCache`, `validate_webhook_auth_headers`, `extract_webhook_delivery_id`, `verify_and_parse_github_push`, `verify_and_parse_gitlab_push`, `httpx`-backed `EmbedProxyClient`, `EmbedProxyError`, `EmbedHealthStatus`, and portal services (`PortalTicket`, `PortalTicketConfigurationError`, `PortalTicketError`, `PortalTicketSigner`, `PortalTicketLogFilter`, `install_portal_access_log_filter`, `resolve_portal_csp_origin`, `build_portal_csp`, `build_portal_headers`)
- Top-level `api_index` re-exports all public symbols above (`__main__.py` uses stdlib `argparse`: `python -m api_index [--host 127.0.0.1] [--port 8081]`).
