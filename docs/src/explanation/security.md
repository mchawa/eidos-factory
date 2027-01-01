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

## 4. SSRF & Secret-Env Reference Hardening

- HTTP admin APIs reject `file://` URLs and local filesystem paths (`allow_local_paths=False`), enforce `https://`, and block cloud metadata hosts, AWS IMDSv2 IPv6 (`fd00:ec2::/64`), `0.0.0.0/8`, CGNAT (`100.64.0.0/10`), deprecated site-local IPv6 (`fec0::/10`), mixed Teredo IPv6 addresses, link-local, loopback, and private/cluster-internal hosts.
- Repositories never store raw Forge tokens, webhook secrets, or GitHub App PEM private keys in PostgreSQL — only env-var names (`token_env`, `webhook_secret_env`, `github_app_private_key_env`) or mounted secret-file paths (`github_app_private_key_file`). Raw PEM headers/material are rejected at both the schema and validator layers.
- `validate_secret_env_ref` enforces a hard built-in denylist (`DATABASE_URL`, `ADMIN_API_TOKEN`, `EMBED_INTERNAL_TOKEN`, `CONSOLE_SESSION_SECRET`, `S3_*`, `RUSTFS_*`, `POSTGRES_*`, `EIDOS_*`, `INDEXER_*`, `KUBERNETES_*`, `LD_*`, `PYTHON*`, `UV_*`, `PATH`, etc.) plus an optional strict operator allowlist (`ALLOWED_SECRET_ENVS`).
- `validate_secret_file_ref` / `resolve_secret_file` restrict `github_app_private_key_file` to regular, non-world-writable UTF-8 files (`<= 64 KiB`) inside `ALLOWED_SECRET_FILE_DIRS` (default `/var/run/secrets/eidos-factory,/run/secrets/eidos-factory,/etc/eidos-factory/secrets`), rejecting `..` traversal and symlink escapes while permitting kubelet atomic-rotation `..data` symlinks within the allowed mount root.
- `worker-indexer` signs short-lived (`<= 600s`) RS256 GitHub App JWTs in pure Python (unencrypted PKCS#1/PKCS#8 RSA `>= 2048`-bit keys with Chaum blinding and fault self-check), caches installation tokens per `(api_base_url, app_id, installation_id, key_source_kind, key_ref)` with proactive refresh before expiry and race-safe invalidation on auth errors, refuses HTTP redirects on token exchange, passes tokens strictly via ephemeral `0o700` `GIT_ASKPASS` (`x-access-token`), and redacts PEMs, JWTs, and installation tokens from all errors and logs.

## 5. Container & Kubernetes Network Isolation

- **Secrets partitioning**: `eidos-factory-db-secrets` is never mounted into `svc-embed` or `web-console`; `eidos-factory-indexer-secrets` (Forge clone PATs) and optional `eidos-factory-github-app-secrets` (read-only PEM volume, `defaultMode: 292` / `0444`) are mounted strictly into `worker-indexer`.
- **NetworkPolicies**:
  - `postgres` (`5432`) accepts connections **only** from `api-index`, `worker-indexer`, and `migration`.
  - `svc-embed` (`8082`) accepts connections **only** from `api-index` and `worker-indexer`, and its egress policy blocks TCP `5432` and all private/CGNAT/metadata CIDRs.
  - `web-console` (`3000`) egress is locked strictly to CoreDNS and `api-index:8081`.
- **Hardened runtimes**: Every container runs non-root (`UID 70` Postgres, `10001` RustFS, `1000` apps), `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `seccompProfile: RuntimeDefault`, `automountServiceAccountToken: false`, and bounded `emptyDir.sizeLimit`.
