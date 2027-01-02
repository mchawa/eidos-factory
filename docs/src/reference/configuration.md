# Configuration & Environment Variables

`eidos-factory` separates **bootstrap/infrastructure configuration** (environment variables and Kubernetes `ConfigMap`/`Secret`) from **runtime platform settings** (PostgreSQL `server_settings` singleton editable live via `/settings` or `PUT /v1/admin/settings`).

## Environment Templates

- **Docker Compose (split stacks)**:
  - `deploy/compose/.env.infra.example` — infrastructure backing stores (`docker-compose.infra.yml`)
  - `deploy/compose/.env.apps.example` — application services (`docker-compose.apps.yml`)
- **Per-service local development templates** (strictly scoped to each service's trust boundary):
  - `apps/api-index/config/.env.example`
  - `apps/svc-embed/config/.env.example` (zero `DATABASE_URL`)
  - `apps/worker-indexer/config/.env.example`
  - `apps/web-console/config/.env.example` (zero `DATABASE_URL` or Forge tokens)
- **Kubernetes & Observability**:
  - `deploy/k8s/` — Kustomize `base/` + `overlays/external-s3/`
  - `deploy/helm/eidos-factory/` — Helm v3 chart (`values.yaml`, `values-victoriastack.yaml`, `values.schema.json`, optional Argo CD `PreSync` hooks, VictoriaStack `VMServiceScrape` / `VMRule` (metrics + VictoriaLogs) & optional Prometheus `ServiceMonitor` / `PrometheusRule`, Grafana datasource provisioning & dashboards `dashboards/eidos-factory-{overview,logs}.json`)

## PostgreSQL 18

| Variable | Default | Required On | Purpose |
| :--- | :--- | :--- | :--- |
| `DATABASE_URL` | — | `migrate-api-index`, `migrate-worker-indexer`, `api-index`, `worker-indexer` | PostgreSQL 18 connection URI (`postgresql://...` normalized to Psycopg v3 async driver). **Never set on `svc-embed` or `web-console`.** |
| `DB_POOL_SIZE` | `5` | `api-index`, `worker-indexer` | Base SQLAlchemy async connection pool size per replica |
| `DB_MAX_OVERFLOW` | `10` | `api-index`, `worker-indexer` | Max burst overflow connections above `DB_POOL_SIZE` per replica |
| `DB_POOL_RECYCLE` | `1800` | `api-index`, `worker-indexer` | Connection recycle interval in seconds to prevent stale idle connections |
| `POSTGRES_USER` | `eidos` | `postgres` | Database superuser / owner |
| `POSTGRES_PASSWORD` | — | `postgres` | Database password |
| `POSTGRES_DB` | `eidos_factory` | `postgres` | Database name |

## Object Storage (RustFS / S3 / Filesystem)

| Variable | Default | Required On | Purpose |
| :--- | :--- | :--- | :--- |
| `STORAGE_BACKEND` | `s3` (if `S3_ENDPOINT_URL` set) else `filesystem` | `migrate-api-index`, `api-index`, `worker-indexer`, `svc-embed`, `model-seed` | `s3` or `filesystem` |
| `S3_ENDPOINT_URL` | `http://rustfs:9000` | `s3` backend | Internal S3/RustFS API endpoint |
| `S3_PUBLIC_ENDPOINT_URL` | `S3_ENDPOINT_URL` | `api-index` | Public endpoint used when signing `302` presigned GET URLs for external clients |
| `S3_BUCKET` | `eidos-factory` | `s3` backend | Target bucket for immutable snapshots, static portals, & optional model cache |
| `S3_REGION` | `us-east-1` | `s3` backend | AWS SigV4 credential scope region |
| `S3_ACCESS_KEY_ID` | — | `s3` backend | S3 / RustFS access key |
| `S3_SECRET_ACCESS_KEY` | — | `s3` backend | S3 / RustFS secret key |
| `S3_SESSION_TOKEN` | *(unset)* | `s3` backend | Optional temporary AWS STS session token included in SigV4 signing (`X-Amz-Security-Token`) |
| `S3_FORCE_PATH_STYLE` | `true` | `s3` backend | Must be `true` for RustFS (`:9000`); set `false` for virtual-hosted AWS S3 |
| `S3_TIMEOUT_SECONDS` | `60` | `s3` backend | Per-request S3 HTTP timeout in seconds |
| `S3_AUTO_CREATE_BUCKET` | `true` (`false` in `external-s3`) | `migrate-api-index` | Controls whether `migrate.sh` calls region-aware `ensure_bucket()`; set `false` (or `SKIP_BUCKET_ENSURE=true`) for pre-provisioned least-privilege IAM buckets |
| `SNAPSHOT_LOCAL_DIR` | `.eidos-factory-snapshots` | `filesystem` backend | Local directory for unit tests and dev setups |
| `RUSTFS_ACCESS_KEY` / `RUSTFS_SECRET_KEY` | — | `rustfs` | Root credentials for bundled RustFS container (UID `10001`) |

## `api-index` (`:8081`)

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `ADMIN_API_TOKEN` | — (required) | Bootstrap admin Bearer token (never persisted in DB; also accepted at Web Console `/login`) |
| `EMBED_SERVICE_URL` | `http://svc-embed:8082` | Internal URL for `svc-embed` proxy and health checks |
| `EMBED_INTERNAL_TOKEN` | — (required when `EMBED_SERVICE_URL` set) | Internal Bearer token sent to `svc-embed` (client tokens are never forwarded) |
| `EMBED_PROXY_TIMEOUT_SECONDS` | `35` | Upstream embed proxy timeout (strictly greater than `svc-embed`'s `30s` `EMBED_REQUEST_TIMEOUT_SECONDS` so `504` propagates cleanly) |
| `ALLOWED_SECRET_ENVS` | unset (uses built-in denylist) | Optional comma-separated allowlist restricting env var names accepted for repo/profile/discovery `token_env`, `webhook_token_env`, `webhook_secret_env`, and `github_app_private_key_env` |
| `ALLOWED_SECRET_FILE_DIRS` | `/var/run/secrets/eidos-factory,/run/secrets/eidos-factory,/etc/eidos-factory/secrets` | Optional comma-separated allowlist of absolute secret mount directories accepted for repo or credential-profile `github_app_private_key_file` |
| `GITHUB_WEBHOOK_SECRET` | `""` | Default GitHub HMAC-SHA256 webhook secret (referenced via repo/discovery `webhook_secret_env`) |
| `GITLAB_WEBHOOK_TOKEN` | `""` | Default GitLab webhook token (referenced via repo/discovery `webhook_secret_env`) |
| `API_INDEX_ALLOW_PRIVATE_CLONE_HOSTS` | `false` | Opt-in allowlist for private RFC1918/ULA hosts on `clone_url` and self-hosted discovery `api_base_url` (never relaxes cloud metadata/link-local blocks) |
| `API_INDEX_ALLOW_LOOPBACK_CLONE_HOSTS` | `false` | Opt-in allowlist for loopback hosts on `clone_url` / discovery `api_base_url` (local dev/tests only) |
| `API_INDEX_TRUST_PROXY_HEADERS` | `false` | Opt-in trust of `X-Forwarded-Host`/`X-Forwarded-Proto` for Portal CSP origin derivation when `server_settings.public_api_url` is unset |
| `PORTAL_SIGNING_SECRET` | unset (falls back to HMAC-SHA256 subkey derived from `ADMIN_API_TOKEN`) | Optional HMAC-SHA256 secret signing `/v1/portal/{ticket}` capabilities; mounted strictly on `api-index` (`eidos-factory-api-secrets`), never on `worker-indexer`, `svc-embed`, or `web-console` |
| `PORTAL_TICKET_TTL_SECONDS` | `3600` (`60..86400`) | Default lifetime in seconds for minted stateless portal viewing tickets |
| `LOG_LEVEL` | `INFO` | Structured JSON log level |

## `svc-embed` (`:8082`, DB-Free)

`svc-embed` supports two backends selected via `EMBED_BACKEND`: **`harrier`** (default local warm Harrier ONNX worker pool) and **`openai_compat`** (model-agnostic OpenAI-compatible HTTP `/v1/embeddings` upstream using `httpx` + `orjson`, zero LLM SDKs). When `EMBED_BACKEND=openai_compat`, RustFS/S3 model-cache sync, `/models`, and `model-seed` are skipped completely.

| Variable | Default | Mode | Purpose |
| :--- | :--- | :--- | :--- |
| `EMBED_INTERNAL_TOKEN` | — (required) | All | Shared internal Bearer token required on `POST /v1/embed` (fail-closed `401` if unset) |
| `EMBED_BACKEND` | `harrier` | All | Embedding backend: `harrier` (local warm Harrier ONNX worker pool) or `openai_compat` (OpenAI-compatible HTTP `/v1/embeddings` upstream) |
| `EMBED_ENABLED` | `true` | All | Set `false` to disable embeddings (skips model sync and upstream init; `/readyz` returns `200`, `POST /v1/embed` returns `503`) |
| `EMBED_WORKERS` | `2` | All | Number of persistent warm `python -m svc_embed.services.harrier` subprocesses (also the default for `EMBED_UPSTREAM_MAX_CONCURRENCY`) |
| `EMBED_MAX_QUEUE_DEPTH` | `32` | All | Bounded pending request queue depth; overflow fails fast with `503` + `Retry-After: 1` |
| `EMBED_REQUEST_TIMEOUT_SECONDS` | `30` | All | Per-batch inference/HTTP timeout (`504`; kept lower than `api-index`'s `35s` `EMBED_PROXY_TIMEOUT_SECONDS`) |
| `EMBED_UPSTREAM_URL` | `""` (required when `openai_compat` enabled) | `openai_compat` | Full `http://` or `https://` `/v1/embeddings` URL (allows query params such as Azure `?api-version=...`; rejects control chars, whitespace, `#` fragments, backslashes, and embedded credentials) |
| `EMBED_UPSTREAM_MODEL` | `""` (required when `openai_compat` enabled) | `openai_compat` | Upstream model identifier sent in JSON `"model"` and reported stably as `model_id` across `/readyz` and `/v1/embed` |
| `EMBED_UPSTREAM_API_KEY` | `""` | `openai_compat` | Optional upstream API key (printable ASCII `0x21..0x7E`; leave empty for unauthenticated Ollama/vLLM/TEI; redacted from logs, errors, and `repr`; scoped strictly to `svc-embed`) |
| `EMBED_UPSTREAM_API_KEY_HEADER` | `Authorization` | `openai_compat` | HTTP header name carrying `EMBED_UPSTREAM_API_KEY` (`Authorization` sends `Bearer <key>`; other valid tokens such as `api-key` send raw `<key>`) |
| `EMBED_UPSTREAM_DIMENSIONS` | `""` (unset) | `openai_compat` | Optional positive integer sent as `"dimensions"` in the upstream JSON body, validated against responses, and reported immediately on `/readyz` |
| `EMBED_UPSTREAM_ENCODING_FORMAT` | `float` | `openai_compat` | Upstream `"encoding_format"` JSON field: `float` (default), `base64`, or `none` (omits `encoding_format` for strict proxies) |
| `EMBED_UPSTREAM_MAX_CONCURRENCY` | `EMBED_WORKERS` (`2`) | `openai_compat` | Optional positive integer bounding concurrent in-flight upstream HTTP requests |
| `EMBED_QUERY_PREFIX` | `""` | `openai_compat` | Optional raw prefix prepended to `is_query=true` inputs (preserves trailing spaces, e.g. `"query: "`) |
| `EMBED_DOC_PREFIX` | `""` | `openai_compat` | Optional raw prefix prepended to `is_query=false` inputs (preserves trailing spaces, e.g. `"passage: "`) |
| `EMBED_STARTUP_TIMEOUT_SECONDS` | `120` | `harrier` | Startup/model-load timeout per worker subprocess |
| `EMBED_ONNX_INTRA_OP_THREADS` | *(auto)* | `harrier` | Optional explicit ONNX Runtime / BLAS intra-op thread count per worker (`>= 1`; defaults to cgroup CPU quota / `EMBED_WORKERS`, min `1`; `inter_op_num_threads=1`) |
| `EMBED_MODEL_SYNC_RETRY_SECONDS` | `5` | `harrier` | Initial background retry interval (bounded exponential backoff with jitter up to `60s`) when `svc-embed` is awaiting initial `model-manifest.json` seeding or RustFS readiness |
| `EIDOS_SEMANTIC_MODEL_DIR` | `/models` | `harrier` | Writable directory storing Harrier ONNX model artifacts |
| `EIDOS_SEMANTIC_VARIANT` | `quantized` | `harrier` | Model variant passed to `svc_embed.services.harrier` and `model_seed` (verified against `model-manifest.json`) |
| `HF_HUB_OFFLINE` | `1` (Compose/K8s) | `harrier` | When `1`, runs air-gapped and requires SHA-256 verification against `model-manifest.json` if `EMBED_MODEL_S3_PREFIX` is set |
| `EMBED_MODEL_S3_PREFIX` | `models/harrier-oss-v1-0.6b/quantized` (Compose `.env.apps.example` / K8s / Helm) / `""` (standalone) | `harrier` | S3/RustFS object prefix seeded by `python -m svc_embed.services.model_seed` and synced into `EIDOS_SEMANTIC_MODEL_DIR` on startup (skipped in `openai_compat` mode) |
| `EMBED_SEED_LOCAL_DIR` | *(unset)* | `harrier` (`model-seed`) | Optional pre-staged local directory for `model_seed` offline imports (equivalent to `--local-dir`) |
| `EMBED_SEED_STAGING_DIR` | temp dir (`/staging` in K8s/Compose) | `harrier` (`model-seed`) | Working directory for direct HTTPS Harrier ONNX downloads during `model_seed` |
| `EMBED_SEED_STORAGE_WAIT_SECONDS` | `120` | `harrier` (`model-seed`) | Max seconds `model_seed` retries `ensure_bucket()` while RustFS/S3 finishes booting (`0` fails immediately; equivalent to `--storage-wait-seconds`) |
| `LOG_LEVEL` | `INFO` | All | Structured JSON log level |

## `worker-indexer` (`:8083`)

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `EMBED_SERVICE_URL` | `http://svc-embed:8082` | Internal URL passed to `eidos index semantic sync` |
| `EMBED_INTERNAL_TOKEN` | — | Internal Bearer token passed to `eidos index semantic sync` |
| `ALLOWED_SECRET_ENVS` | unset | Optional comma-separated allowlist for repo/profile/discovery `token_env`, `webhook_token_env`, `webhook_secret_env`, and `github_app_private_key_env` resolution |
| `ALLOWED_SECRET_FILE_DIRS` | `/var/run/secrets/eidos-factory,/run/secrets/eidos-factory,/etc/eidos-factory/secrets` | Optional comma-separated allowlist of absolute secret mount directories permitted for repo or credential-profile `github_app_private_key_file` |
| `INDEXER_WORK_DIR` | `/work` | Ephemeral workspace holding LRU bare Git mirrors and detached worktrees |
| `INDEXER_MAX_CONCURRENCY` | `2` | Concurrent indexing job slots per worker replica |
| `INDEXER_MAX_MIRROR_DISK_MB` | `4096` | LRU disk budget for bare Git mirrors before oldest mirrors are evicted |
| `INDEXER_LEASE_SECONDS` | `300` | PostgreSQL job lease TTL (heartbeats renew every `lease_seconds / 3`) |
| `INDEXER_SHUTDOWN_GRACE_SECONDS` | `20` | Bounded graceful drain window on `SIGTERM` before cancelling active slots and releasing DB leases |
| `INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS` | `120` | Per-job timeout for fail-open `eidos portal build -p eidos -o <dir> --no-single-file` subprocesses |
| `INDEXER_ORPHAN_GC_INTERVAL_SECONDS` | `3600` | Interval between leader-elected unreferenced S3 object GC sweeps (`snapshots/` and `portals/`) |
| `INDEXER_ORPHAN_MIN_AGE_SECONDS` | `3600` | Minimum age before deleting unreferenced S3 objects (clamped to `>= max(3600, 2 * lease_seconds)`) |
| `INDEXER_POLLER_ENABLED` | `true` | Enable leader-elected concurrent `git ls-remote --heads` repository polling |
| `INDEXER_POLL_CONCURRENCY` | `8` | Maximum concurrent `git ls-remote --heads` checks on the leader replica |
| `INDEXER_MAX_MATCHED_BRANCHES_PER_REPO` | `50` | Maximum matched remote branches per repository (`1..500`) before deterministic capping (always keeping `default_branch` if matched) |
| `INDEXER_DISCOVERY_ENABLED` | `true` | Enable leader-elected GitHub Org / GitLab Group auto-discovery |
| `INDEXER_DISCOVERY_TICK_SECONDS` | `15.0` | Leader wake interval for checking due/requested `discovery_sources` |
| `INDEXER_DISCOVERY_CONCURRENCY` | `4` | Maximum concurrent upstream `eidos/` checks and webhook provisioning calls per source |
| `INDEXER_DISCOVERY_HTTP_TIMEOUT_SECONDS` | `15.0` | Per-request timeout for GitHub / GitLab discovery API calls |
| `INDEXER_DISCOVERY_MAX_PAGES` | `100` | Hard pagination cap per discovery sync to bound API quota usage |
| `INDEXER_DISCOVERY_BASE_BACKOFF_SECONDS` | `60` | Base exponential backoff delay after transient discovery errors or rate limits |
| `INDEXER_DISCOVERY_MAX_BACKOFF_SECONDS` | `3600` | Maximum discovery error backoff ceiling |
| `INDEXER_ALLOW_PRIVATE_CLONE_HOSTS` | `false` | Opt-in allowlist for private RFC1918/ULA hosts on Git mirrors and self-hosted discovery APIs (blocks cloud metadata/link-local) |
| `INDEXER_ALLOW_LOOPBACK_CLONE_HOSTS` | `false` | Opt-in allowlist for loopback hosts on Git mirrors and discovery APIs (local dev/tests only) |
| `GITHUB_TOKEN` / `GITLAB_TOKEN` | `""` | Read-only Forge PATs referenced via repo/profile/discovery `token_env` (ephemeral `0o700` `GIT_ASKPASS` and discovery API auth); GitHub App repos and Org discovery sources use short-lived permission-scoped installation tokens instead, and `webhook_token_env` isolates optional least-privilege webhook provisioning PATs. Webhook verification secrets (`GITHUB_WEBHOOK_SECRET`/`GITLAB_WEBHOOK_TOKEN`) belong strictly on `api-index` |
| `LOG_LEVEL` | `INFO` | Structured JSON log level |

## `web-console` (`:3000`)

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `API_INDEX_URL` | `http://api-index:8081` | Upstream `api-index` base URL |
| `CONSOLE_SESSION_SECRET` | — (required, `>= 32` chars) | Secret key for HKDF-SHA256 + AES-256-GCM HttpOnly cookies (`__Host-`-prefixed when secure; fails closed if unset or `< 32` chars) |
| `CONSOLE_COOKIE_SECURE` | `true` (prod) / `false` (local Compose) | Sets `Secure` attribute and `__Host-` prefix on session cookies and upgrades proxied Portal CSP scheme to `https:` behind TLS termination |
| `CONSOLE_PUBLIC_ORIGIN` | unset | Optional bare `http://` or `https://` public origin (e.g. `https://console.example.com`) emitted in `/portal/:ticket/*` CSP headers behind reverse proxies |
| `CONSOLE_TRUST_PROXY_HEADERS` | `false` | Opt-in trust of `X-Forwarded-Host`/`X-Forwarded-Proto` for `/portal/:ticket/*` CSP origin derivation when `CONSOLE_PUBLIC_ORIGIN` is unset |
| `PORT` | `3000` | SSR HTTP listen port bound by `server.mjs` |

## Runtime Platform Settings (`server_settings` Table)

Editable live in `/settings` or `PUT /v1/admin/settings`:

- `enable_embeddings` (`bool`, default `true`)
- `default_history_depth` (`1..100000`, default `500`)
- `default_max_snapshots` (`1..100`, default `5`)
- `default_poll_interval_seconds` (`0..86400`, default `300`; `0` disables polling by default)
- `public_api_url` (`string | null`, rendered in Web Console developer snippets and used as canonical CSP origin for `api-index` portal HTML responses)
- `default_rate_limit_rpm` (`1..100000`, default `120`)
- `presigned_redirect_enabled` (`bool`, default `false`)
- `presigned_ttl_seconds` (`30..3600`, default `300`)
- `portal_enabled` (`bool`, default `false`; global default for static Eidos Portal hosting, overridable per repository via `repos.portal_enabled`)
