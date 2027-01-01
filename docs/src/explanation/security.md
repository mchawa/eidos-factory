# Security, Auth & Isolation

Every boundary in `eidos-factory` follows fail-closed least-privilege defaults verified by automated `INV-*` tests.

## 1. Zero LLM or ML/ONNX SDKs in Workspace (`POL-ZERO-LLM-SDKS`)

`tests/test_policy_zero_llm_sdks.py` enforces across every Python `pyproject.toml`, `apps/web-console/package.json`, `uv.lock`, and `src/` AST that zero LLM SDKs and zero ML/ONNX packages (`huggingface-hub`, `onnxruntime`, `transformers`, `tokenizers`, `torch`, etc.) enter the application workspace. Harrier ONNX runs strictly inside the isolated `/opt/eidos` tool venv in `apps/svc-embed/Dockerfile`.

## 2. Repo-Scoped SHA-256 API Tokens

- Plaintext tokens (`eidos_rk_...` for read, `eidos_ak_...` for admin) are generated with cryptographic randomness and shown **exactly once** on creation.
- PostgreSQL stores only the 64-hex SHA-256 digest (`api_tokens.token_hash`), short prefix, role (`read` | `admin`), scope mode (`all_repos` | `selected_repos`), optional `expires_at`, `revoked_at`, and per-token `rate_limit_rpm`.
- Database CHECK constraint `role != 'admin' OR scope_mode = 'all_repos'` prevents misconfigured scoped admin tokens.
- Bootstrap `ADMIN_API_TOKEN` allows zero-lockout initial deployment and disaster recovery without storing plaintext secrets in the database.

## 3. Web Console AEAD Session Security

- `web-console` fails closed on startup and on every request if `CONSOLE_SESSION_SECRET` is unset or shorter than 32 characters.
- Sessions are sealed with `HKDF-SHA256` + `AES-256-GCM` (fresh 16-byte salt + 12-byte IV + authenticated `exp` and AAD) in an `HttpOnly; SameSite=Strict` cookie (`Secure` enabled in Kubernetes).
- Logout requires `POST /logout` (`GET /logout` returns `405`) and clears the cookie with `Expires=Thu, 01 Jan 1970 00:00:00 GMT`. Upstream `401`/`403` responses automatically clear the cookie and redirect to `/login`.
- Post-login `next` redirect paths re-check `//` after `new URL(...)` normalization to prevent open redirects.

## 4. SSRF, ReDoS & Secret-Env Reference Hardening

- HTTP admin APIs and `worker-indexer` discovery HTTP calls reject `file://` URLs and local filesystem paths (`allow_local_paths=False`), block cloud metadata hosts (`169.254.169.254`, AWS IMDSv2 IPv6 `fd00:ec2::/64`), `0.0.0.0/8`, CGNAT (`100.64.0.0/10`), deprecated site-local IPv6 (`fec0::/10`), mixed Teredo IPv6 addresses, link-local, loopback, and private/cluster-internal hosts by default (explicit `*_ALLOW_PRIVATE_CLONE_HOSTS` / `*_ALLOW_LOOPBACK_CLONE_HOSTS` opt-ins never relax cloud metadata/link-local blocks). Discovery HTTP clients disable automatic redirect following and reject cross-origin pagination links (`Link: rel="next"`) to prevent credential exfiltration.
- Discovery `include_regex` and `exclude_regex` patterns pass strict static ReDoS validation (`validate_safe_regex`: rejecting backreferences, lookarounds, nested quantifiers, quantified alternations, exponential chained alternations, and unanchored multi-quantifier backtracking) before persistence or compilation.
- Repositories and discovery sources never store raw Forge tokens or webhook secrets in PostgreSQL — only env-var names (`token_env`, `webhook_secret_env`).
- `validate_secret_env_ref` enforces a hard built-in denylist (`DATABASE_URL`, `ADMIN_API_TOKEN`, `EMBED_INTERNAL_TOKEN`, `CONSOLE_SESSION_SECRET`, `S3_*`, `RUSTFS_*`, `POSTGRES_*`, `EIDOS_*`, `INDEXER_*`, `KUBERNETES_*`, `LD_*`, `PYTHON*`, `UV_*`, `PATH`, etc.) plus an optional strict operator allowlist (`ALLOWED_SECRET_ENVS`).

## 5. Container & Kubernetes Network Isolation

- **Secrets partitioning**: `eidos-factory-db-secrets` is never mounted into `svc-embed` or `web-console`; `eidos-factory-indexer-secrets` (Forge PATs and optional auto-provision webhook secrets) is mounted strictly into `worker-indexer`.
- **NetworkPolicies**:
  - `postgres` (`5432`) accepts connections **only** from `api-index`, `worker-indexer`, and `migration`.
  - `svc-embed` (`8082`) accepts connections **only** from `api-index` and `worker-indexer`, and its egress policy blocks TCP `5432` and all private/CGNAT/metadata CIDRs.
  - `web-console` (`3000`) egress is locked strictly to CoreDNS and `api-index:8081`.
- **Hardened runtimes**: Every container runs non-root (`UID 70` Postgres, `10001` RustFS, `1000` apps), `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `seccompProfile: RuntimeDefault`, `automountServiceAccountToken: false`, and bounded `emptyDir.sizeLimit`.
