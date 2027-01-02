# Security, Auth & Isolation

Every boundary in `eidos-factory` follows fail-closed least-privilege defaults governed by `POL-SECURITY-SCOPE` and verified by automated `INV-*` tests.

## 1. Security Scope & Trust Boundaries (`POL-SECURITY-SCOPE`)

`eidos-factory` is designed as a **single-organization, self-hosted platform** (Docker Compose, Kustomize, or Helm) deployed behind **operator-managed TLS termination** (Ingress controller, reverse proxy, or private VPN/mesh).

### Trust Actors

| Actor | Trust Level | Security Boundary |
| :--- | :--- | :--- |
| **Cluster / Host Operator** | **Trusted** | Controls pod environment variables, mounted volumes, TLS Ingress, and Compose/Kustomize/Helm manifests. Operator config is trusted input; secret values remain redacted in logs, errors, and `repr()`. |
| **Authenticated Factory Admin** (`role=admin` / `ADMIN_API_TOKEN`) | **Semi-trusted** | Manages repos, credential profiles, discovery sources, tokens, and settings. Blocked from exfiltrating control-plane operator secrets (`validate_secret_env_ref`, `validate_secret_file_ref`) or reaching cloud metadata (`169.254.169.254`, `fd00:ec2::/64`). |
| **Scoped Read-Token Client** (`role=read`) | **Untrusted outside granted repos** | Authenticated via SHA-256 Bearer tokens; receives `403` before repo lookup on unauthorized repos and obeys per-token `POST /v1/embed` rate limits and body caps. |
| **Repository Content / Branch & PR Authors** | **Untrusted** | Git trees, branches, `eidos/` specs, portal HTML/SVG assets, and webhook payloads are untrusted for traversal, symlink escapes, Git protocol/flag injection, ReDoS, and XSS (`CSP: sandbox allow-scripts` opaque origin). |
| **Unauthenticated Network Caller** | **Untrusted** | Limited to intentionally unauthenticated ingress routes (`/login`, HMAC-verified webhooks, signed stateless portal tickets, and—unless restricted at Ingress—`/healthz`, `/readyz`, and `/metrics` on Ingress-exposed services). |

### Explicitly Out of Scope (Non-Bugs)

To prevent recurring false positives during security reviews and automated scans, the following are explicitly **out of scope** under `POL-SECURITY-SCOPE`:

- **Operator-controlled environment variables, container mounts, and Helm/Compose/Kustomize manifests treated as attacker inputs**: An operator who controls pod env vars (`DATABASE_URL`, `S3_ENDPOINT_URL`, `EMBED_SERVICE_URL`, `EMBED_UPSTREAM_URL`, `EIDOS_SEMANTIC_MODEL_DIR`, `ALLOWED_SECRET_ENVS`, etc.), volume mounts, or manifests already controls container execution. *(Accidental secret leakage into logs/errors/`repr()`, or letting API callers select control-plane env vars via `token_env`/`webhook_secret_env`, remains strictly **in scope**.)*
- **Plain HTTP on pod-internal service ports**: Services listen on plain HTTP internally (`:8081`, `:8082`, `:8083`, `:3000`, internal RustFS `:9000`, PostgreSQL `:5432`) behind operator-managed TLS termination at Ingress / reverse proxy.
- **Unauthenticated `/healthz`, `/readyz`, and `/metrics` endpoints on service ports**: Intentionally unauthenticated on pod listeners for Kubernetes kubelet probes and internal scrapers. `svc-embed:8082` and `worker-indexer:8083` are never exposed via Ingress and remain isolated by `NetworkPolicies`; on Ingress-exposed `api-index:8081` and `web-console:3000`, operators should restrict Ingress path prefixes (e.g., `/v1/` and `/webhooks/`) or block `/metrics` at the reverse proxy if metrics must remain strictly internal-only.
- **Multi-tenant SaaS customer isolation**: Deployments are scoped to a single organization rather than mutually untrusted multi-tenant SaaS customers.

## 2. Zero LLM SDKs & Isolated ONNX Runtime (`POL-ZERO-LLM-SDKS`)

`tests/test_policy_zero_llm_sdks.py` enforces across every Python `pyproject.toml`, `apps/web-console/package.json`, `uv.lock`, and `src/` AST that zero LLM SDKs exist anywhere in the workspace, and that ML/ONNX/HF packages (`onnxruntime`, `tokenizers`, and transitive `huggingface-hub`, plus `numpy`) stay strictly isolated inside `apps/svc-embed` (never reachable from `factory-core`, `api-index`, `worker-indexer`, or `web-console`). In the default `EMBED_BACKEND=harrier` mode, Harrier ONNX inference runs inside secret-stripped `python -m svc_embed.services.harrier` worker subprocesses with zero `eidos-ai` CLI wrapper. In the optional `EMBED_BACKEND=openai_compat` mode, `svc-embed` calls OpenAI-compatible HTTP `/v1/embeddings` endpoints directly with `httpx`, `orjson`, and Python stdlib (`math`, `struct`, `base64`)—still installing and importing zero LLM SDKs.

## 3. Repo-Scoped SHA-256 API Tokens

- Plaintext tokens (`eidos_rk_...` for read, `eidos_ak_...` for admin) are generated with cryptographic randomness and shown **exactly once** on creation.
- PostgreSQL stores only the 64-hex SHA-256 digest (`api_tokens.token_hash`), short prefix, role (`read` | `admin`), scope mode (`all_repos` | `selected_repos`), optional `expires_at`, `revoked_at`, and per-token `rate_limit_rpm`.
- Database CHECK constraint `role != 'admin' OR scope_mode = 'all_repos'` prevents misconfigured scoped admin tokens.
- Bootstrap `ADMIN_API_TOKEN` allows zero-lockout initial deployment and disaster recovery without storing plaintext secrets in the database.

## 4. Web Console AEAD Session Security

- `web-console` fails closed on startup and on every request if `CONSOLE_SESSION_SECRET` is unset or shorter than 32 characters.
- Sessions are sealed with `HKDF-SHA256` + `AES-256-GCM` (fresh 16-byte salt + 12-byte IV + authenticated `exp` and AAD) in an `HttpOnly; SameSite=Strict` cookie (`Secure` enabled in Kubernetes).
- Logout requires `POST /logout` (`GET /logout` returns `405`) and clears the cookie with `Expires=Thu, 01 Jan 1970 00:00:00 GMT`. Upstream `401`/`403` responses automatically clear the cookie and redirect to `/login`.
- Post-login `next` redirect paths re-check `//` after `new URL(...)` normalization to prevent open redirects.

## 5. SSRF, ReDoS & Secret-Env Reference Hardening

- HTTP admin APIs and `worker-indexer` discovery HTTP calls reject `file://` URLs and local filesystem paths (`allow_local_paths=False`), block cloud metadata hosts (`169.254.169.254`, AWS IMDSv2 IPv6 `fd00:ec2::/64`), `0.0.0.0/8`, CGNAT (`100.64.0.0/10`), deprecated site-local IPv6 (`fec0::/10`), mixed Teredo IPv6 addresses, link-local, loopback, and private/cluster-internal hosts by default (explicit `*_ALLOW_PRIVATE_CLONE_HOSTS` / `*_ALLOW_LOOPBACK_CLONE_HOSTS` opt-ins never relax cloud metadata/link-local blocks). Discovery HTTP clients disable automatic redirect following and reject cross-origin pagination links (`Link: rel="next"`) to prevent credential exfiltration.
- Discovery `include_regex` and `exclude_regex` patterns pass strict static ReDoS validation (`validate_safe_regex`: rejecting backreferences, lookarounds, nested quantifiers, quantified alternations, exponential chained alternations, and unanchored multi-quantifier backtracking) before persistence or compilation.
- Credential profiles (`forge_credentials`), repositories, and discovery sources never store raw Forge tokens, webhook secrets, or GitHub App PEM private keys in PostgreSQL — only env-var names (`token_env`, `webhook_token_env`, `webhook_secret_env`, `github_app_private_key_env`) or mounted secret-file paths (`github_app_private_key_file`). Raw PEM headers/material are rejected at both the schema and validator layers, and `GET /v1/repos` omits all internal credential/profile fields.
- `validate_secret_env_ref` enforces a hard built-in denylist (`DATABASE_URL`, `ADMIN_API_TOKEN`, `EMBED_INTERNAL_TOKEN`, `EMBED_UPSTREAM_API_KEY`, `EMBED_*`, `CONSOLE_SESSION_SECRET`, `PORTAL_SIGNING_SECRET`, `PORTAL_*`, `S3_*`, `RUSTFS_*`, `POSTGRES_*`, `EIDOS_*`, `INDEXER_*`, `KUBERNETES_*`, `LD_*`, `PYTHON*`, `UV_*`, `PATH`, etc.) plus an optional strict operator allowlist (`ALLOWED_SECRET_ENVS`).
- `validate_secret_file_ref` / `resolve_secret_file` restrict `github_app_private_key_file` to regular, non-world-writable UTF-8 files (`<= 64 KiB`) inside `ALLOWED_SECRET_FILE_DIRS` (default `/var/run/secrets/eidos-factory,/run/secrets/eidos-factory,/etc/eidos-factory/secrets`), rejecting `..` traversal and symlink escapes while permitting kubelet atomic-rotation `..data` symlinks within the allowed mount root.
- `discovery_sources.webhook_token_env` isolates least-privilege webhook-provisioning tokens from broader discovery/clone credentials and fails closed into `webhook_errors` when configured but missing/invalid (falling back to the resolved discovery credential only when `webhook_token_env` is unset).
- `worker-indexer` signs short-lived (`<= 600s`) RS256 GitHub App JWTs in pure Python (unencrypted PKCS#1/PKCS#8 RSA `>= 2048`-bit keys with Chaum blinding and fault self-check), caches installation tokens per `(api_base_url, app_id, installation_id, key_source_kind, key_ref)` with proactive refresh before expiry and race-safe invalidation on auth errors (including 401 refresh retries in Org auto-discovery), refuses HTTP redirects on token exchange, passes tokens strictly via ephemeral `0o700` `GIT_ASKPASS` (`x-access-token`), and redacts PEMs, JWTs, webhook tokens, and installation tokens from all errors and logs.
- In `EMBED_BACKEND=openai_compat` mode, `svc-embed` validates `EMBED_UPSTREAM_URL` (permitting `http://`/`https://` and query strings such as Azure `?api-version=...`, while rejecting control characters, whitespace, `#` fragments, backslashes, and embedded `user:pass@` credentials), disables redirects (`follow_redirects=False` on both the shared `httpx.AsyncClient` and per-request calls so `EMBED_UPSTREAM_API_KEY` cannot leak across redirects), validates `EMBED_UPSTREAM_API_KEY` as printable ASCII (`0x21..0x7E`) and `EMBED_UPSTREAM_API_KEY_HEADER` as a valid non-protocol HTTP header token, redacts raw and URL-encoded keys from errors/logs/`repr`, and caps streaming response reads at `16 MiB` to prevent memory exhaustion.

## 6. Container & Kubernetes Network Isolation

- **Secrets partitioning**: `eidos-factory-db-secrets` is never mounted into `svc-embed` or `web-console`; `eidos-factory-embed-secrets` (`EMBED_INTERNAL_TOKEN` and optional `EMBED_UPSTREAM_API_KEY`) is mounted strictly into `svc-embed` (`EMBED_UPSTREAM_API_KEY` is never exposed to `api-index`, `worker-indexer`, `web-console`, or `model-seed`); `eidos-factory-indexer-secrets` (Forge clone PATs and optional auto-provision webhook secrets) and optional `eidos-factory-github-app-secrets` (read-only PEM volume, `defaultMode: 292` / `0444`) are mounted strictly into `worker-indexer`; `PORTAL_SIGNING_SECRET` lives strictly in `eidos-factory-api-secrets` (mounted ONLY on `api-index`, never on `web-console`, `worker-indexer`, or `svc-embed`).
- **NetworkPolicies**:
  - `postgres` (`5432`) accepts connections **only** from `api-index`, `worker-indexer`, and `migration`.
  - `svc-embed` (`8082`) accepts connections **only** from `api-index` and `worker-indexer`. In the base manifests (air-gapped `harrier` default), `svc-embed-egress` allows only CoreDNS and RustFS (`9000`), blocking TCP `5432` and all external internet egress. When running `EMBED_BACKEND=openai_compat` against an external cloud provider (OpenAI, Azure OpenAI, Gemini), add a Kustomize overlay patching `svc-embed-egress` with outbound `TCP 443` while preserving private/CGNAT/loopback/metadata (`169.254.0.0/16`) CIDR exclusions (or target an explicit in-cluster service selector/port for self-hosted Ollama/vLLM/TEI).
  - `web-console` (`3000`) egress is locked strictly to CoreDNS and `api-index:8081`.
- **Hardened runtimes**: Every container runs non-root (`UID 70` Postgres, `10001` RustFS, `1000` apps), `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `seccompProfile: RuntimeDefault`, `automountServiceAccountToken: false`, and bounded `emptyDir.sizeLimit`.

## 7. Static Eidos Portal Isolation, Access-Log Redaction & Stateless Ticket Revocation

- **Strict origin & cookie isolation**:
  - Portal HTML responses enforce `Content-Security-Policy: sandbox allow-scripts; ...` (strictly omitting `allow-same-origin`, `allow-forms`, `allow-top-navigation`, and `allow-popups`) plus `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: private, no-store`. Scripts execute in an opaque `null` origin and cannot access Web Console cookies or origin storage.
  - SVG responses (`image/svg+xml`) enforce `Content-Security-Policy: sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'` (zero script execution) and `X-Frame-Options: DENY`.
  - `web-console` serves portals strictly through its cookie-free `/portal/:ticket/*` proxy (`routes/portal-proxy.ts`), stripping `Cookie` and `Authorization` upstream and `Set-Cookie` downstream, and rejecting non-`GET`/`HEAD` requests with `405` and defensive headers.
  - Behind TLS-terminating reverse proxies, set `server_settings.public_api_url` (for `api-index`) and `CONSOLE_PUBLIC_ORIGIN` (or `CONSOLE_COOKIE_SECURE=true` / `X-Forwarded-Proto: https`) so CSP `script-src`/`style-src`/`connect-src` directives match the browser's external HTTPS origin.
- **Builder filesystem & traversal hardening**: `worker-indexer` rejects symlinked `eidos/` directories before spawning `eidos portal build -p eidos -o <dir> --no-single-file`, rejects symlinked files/directories, non-regular files, unsupported extensions, and bundles exceeding size/file-count caps, and uploads non-HTML assets before `index.html`.
- **Access-log redaction for bearer portal tickets**:
  - Because `/v1/portal/{ticket}/...` and `/portal/{ticket}/...` carry short-lived bearer capability tickets in the URL path, `api-index` automatically installs `PortalTicketLogFilter` on `uvicorn.access` to replace `/v1/portal/<ticket>` with `/v1/portal/[REDACTED]` while preserving trailing asset paths.
  - **Ingress & `web-console` reverse-proxy guidance**: Configure external Ingress controllers (NGINX, Envoy, Traefik, Cloud Load Balancers) and any `web-console` HTTP access loggers to mask or redact path segments matching `/portal/[^/]+` and `/v1/portal/[^/]+` before shipping logs to central log aggregation systems.
- **Stateless ticket revocation & pinning semantics**:
  - Portal tickets are stateless HMAC-SHA256 capabilities scoped to `(repo_id, portal_prefix, expires_at)` (TTL bounded by `PORTAL_TICKET_TTL_SECONDS`, default `3600s`) with zero per-ticket database table. A ticket minted for a specific branch and commit (for example `release/2.x@abc123`) can read only that signed `portal_prefix`; query-parameter overrides (`?branch=`/`?sha=`) on `/v1/portal/{ticket}/*` are ignored, and tampered payloads fail HMAC verification (`401`).
  - The read-only snapshot history endpoint (`GET /v1/repos/{repo_id}/snapshots`) enforces repository scoping before repo lookup (`403`) and omits internal object-storage keys (`zstd_object_key`, `gzip_object_key`) and `portal_prefix`, returning only `has_portal`, `portal_built_at`, and `portal_warning`.
  - **Immediate revocation triggers**: Disabling a repository (`repos.enabled = false`), disabling portal hosting on the repository (`repos.portal_enabled = false`), or disabling global portal hosting (`server_settings.portal_enabled = false` for inheriting repos) revokes active tickets immediately on the next request (`404`). Rotating `PORTAL_SIGNING_SECRET` (or `ADMIN_API_TOKEN` when using the fallback subkey) invalidates all outstanding tickets across every repository immediately (`401`).
  - **API token revocation scope**: Revoking an individual `api_tokens` row prevents minting any new portal tickets immediately, while already-minted tickets remain valid until their short expiry unless portal hosting is disabled for the repo/server or `PORTAL_SIGNING_SECRET` is rotated. Keep `PORTAL_TICKET_TTL_SECONDS` short for sensitive repositories.
