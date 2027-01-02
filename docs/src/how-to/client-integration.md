# Client Contract & `mchawa/eidos` Integration Guide

This page defines the exact wire contract between developer workstations / CI pipelines running the [Eidos CLI (`mchawa/eidos`)](https://github.com/mchawa/eidos) and `eidos-factory` (`api-index`, `svc-embed`, and `worker-indexer`), plus the companion follow-up work planned for `mchawa/eidos` after `eidos-ai==1.4.0`.

## 1. Developer Configuration (`eidos/eidos.yaml`)

Each repository configured with remote snapshots and/or remote semantic embeddings declares its server endpoint, repository ID, and token env-var reference under `context.index` and `context.semantic` in `eidos/eidos.yaml` (never commit raw tokens):

```yaml
version: 1

context:
  index:
    remote_url: https://index.example.com
    repo_id: 42
    token_env: EIDOS_INDEX_REMOTE_TOKEN
    encoding: zstd            # zstd (default) | gzip
    auto_seed: false          # set true to auto-pull when local index.db is absent
  semantic:
    remote_embed_url: null    # optional override; defaults to {context.index.remote_url}/v1/embed
    remote_embed_docs: false  # set true to embed docs remotely during `eidos index semantic sync`
```

| Key | Default | Purpose |
| :--- | :--- | :--- |
| `context.index.remote_url` | `null` | Base `http://` or `https://` URL of `api-index` (no embedded credentials, query string, or fragment) |
| `context.index.repo_id` | `null` | Numeric repository ID assigned by `eidos-factory` |
| `context.index.token_env` | `EIDOS_INDEX_REMOTE_TOKEN` | Environment variable name holding the repo-scoped Bearer token (`^[A-Z_][A-Z0-9_]*$`) |
| `context.index.encoding` | `zstd` | Preferred snapshot wire compression (`zstd` or `gzip`) |
| `context.index.auto_seed` | `false` | Whether `eidos` automatically pulls a remote snapshot when local `index.db` is missing |
| `context.semantic.remote_embed_url` | `null` | Explicit `POST /v1/embed` URL override (when `null`, derived from `{context.index.remote_url}/v1/embed`; overridden by `EIDOS_SEMANTIC_REMOTE_EMBED_URL`) |
| `context.semantic.remote_embed_docs` | `false` | Enable remote document embedding during `eidos index semantic sync` (overridden by `EIDOS_SEMANTIC_REMOTE_EMBED_DOCS`) |

Developers export their repo-scoped read token issued in the Web Console (`/tokens`):

```bash
export EIDOS_INDEX_REMOTE_TOKEN="eidos_rk_..."
```

## 2. Client HTTP Contract (`api-index`, `:8081`)

All client endpoints authenticate with `Authorization: Bearer <token>` (DB-managed `read` or `admin` token, or bootstrap `ADMIN_API_TOKEN`); `POST /v1/embed` additionally enforces per-token rate limiting (`429 Too Many Requests` with `Retry-After`).

### Discover Authorized Repositories — `GET /v1/repos`

Returns only the enabled repositories the Bearer token is authorized to access (`all_repos` or `selected_repos` join), including each repository's `tracked_branches`, default-branch `latest_snapshot`, per-branch `branch_snapshots` (`branch`, `commit_sha`, `schema_version`, `embedding_schema_version`, `has_embeddings`, `built_at`, `uncompressed_bytes`, `zstd_bytes`, `gzip_bytes`), and compact `available_snapshots` array deduplicated per `(commit_sha, schema_version)` and ordered newest → oldest (bounded by effective `max_snapshots`, preserving `is_latest`):

```json
"available_snapshots": [
  {
    "commit_sha": "e5f6a7b8...",
    "schema_version": "4",
    "embedding_schema_version": "harrier-v1",
    "has_embeddings": true,
    "built_at": "2027-01-01T17:00:00+00:00"
  }
]
```

### Pull Immutable SQLite Snapshot — `GET /v1/repos/{repo_id}/index-snapshot`

Query parameters:

- `sha`: `latest` (default) or a pinned Git commit hex SHA.
- `branch`: optional tracked branch name (printable ASCII Git ref). When `sha=latest`, omitting `branch` defaults strictly to `repo.default_branch`. When `sha=<commit>`, omitting `branch` matches across branches preferring `repo.default_branch` on ties, then newest `built_at`.
- `encoding`: `zstd` (default) or `gzip`.
- `schema_version` *(optional)*: Eidos SQLite schema version filter (`1..64` printable non-whitespace characters). Disambiguates multi-schema snapshots sharing the same `commit_sha`, and selects the newest matching snapshot when paired with `sha=latest`.

Conditional caching, redirect & `404` fallback semantics:

1. **Conditional `304 Not Modified`**: Clients send `If-None-Match: "<uncompressed_sha256>"`. `api-index` evaluates `If-None-Match` **before** generating any `302` presigned URL so unchanged clients skip both S3 signing and downloads.
2. **Direct Stream (`200 OK`)**: Default mode when `presigned_redirect_enabled=false`. Streams compressed `.zst`/`.gz` bytes directly from `SnapshotStore` with `Content-Length`, `ETag`, `Vary: Authorization` (emitted across `200`, `302`, and `304`), and `Cache-Control: no-cache` (for `sha=latest`) or `Cache-Control: private, max-age=31536000, immutable` (for pinned SHAs).
3. **Presigned S3 Redirect (`302 Found`)**: When `presigned_redirect_enabled=true` on S3/RustFS backends, `api-index` returns `302 Found` with `Location` signed against `S3_PUBLIC_ENDPOINT_URL` (or `S3_ENDPOINT_URL`), `Cache-Control: private, no-store`, `ETag`, and all `X-Eidos-*` headers below. Clients follow the `302` **without forwarding `Authorization`** to S3/RustFS.
4. **Structured `404 Not Found` (Snapshot Miss)**: When a caller is authorized for an enabled repository and the requested `sha` (or optional `schema_version`) is missing — or its backing object is no longer in object storage on a direct stream request — `api-index` returns `Cache-Control: no-store` with deduplicated `available_snapshots` so a single missed merge-base request immediately provides all retained candidates for client-side schema filtering:
   ```json
   {
     "error": "Snapshot not found.",
     "available_snapshots": [
       {
         "commit_sha": "e5f6a7b8...",
         "schema_version": "4",
         "embedding_schema_version": "harrier-v1",
         "has_embeddings": true,
         "built_at": "2027-01-01T17:00:00+00:00"
       }
     ]
   }
   ```
   When the backing object disappeared from storage on a direct stream request, the requested snapshot row is excluded from `available_snapshots` before applying the `max_snapshots` bound so healthy fallback rows remain visible. When the repository itself is missing or disabled, `api-index` returns `404` with `Cache-Control: no-store` and omits `available_snapshots`; out-of-scope tokens continue receiving `403 Forbidden` before any repository lookup.

!!! note "Private Client Caching & Shared Proxies"
    Pinned-SHA `200 OK` responses emit `Cache-Control: private, max-age=31536000, immutable` alongside `Vary: Authorization` so shared reverse proxies or CDNs never serve authenticated repository snapshots across principals while individual clients can cache immutable commit snapshots safely. For high-bandwidth download offload to object storage or a CDN, enable `presigned_redirect_enabled=true` (`302 Found` with short-lived per-request SigV4 URLs).

Response headers emitted on **`200`, `302`, and `304`**:

| Header | Meaning |
| :--- | :--- |
| `ETag` | Quoted uncompressed SQLite SHA-256 digest (`"<64-hex>"`) |
| `X-Eidos-Repo-Id` | Numeric repository ID |
| `X-Eidos-Branch` | Indexed Git branch name |
| `X-Eidos-Commit-Sha` | Indexed Git commit SHA |
| `X-Eidos-Snapshot-Sha256` | Uncompressed `index.db` SHA-256 hex digest (verify after decompression!) |
| `X-Eidos-Snapshot-Wire-Sha256` | Compressed `.zst`/`.gz` wire SHA-256 hex digest (verify during download!) |
| `X-Eidos-Snapshot-Encoding` | `zstd` or `gzip` |
| `X-Eidos-Snapshot-Uncompressed-Bytes` | Expected decompressed SQLite file size |
| `X-Eidos-Schema-Version` | Eidos SQLite schema version |
| `X-Eidos-Embedding-Schema-Version` | Embedding schema version (empty if no embeddings) |
| `X-Eidos-Has-Embeddings` | `true` or `false` |

!!! note "Read-Only Snapshot Distribution"
    Developer tokens are strictly read-only. Snapshot upload (`PUT`/`POST`/`PATCH`/`DELETE`) is rejected; only `worker-indexer` builds and publishes snapshots from verified Git commits. All `eidos context`, `eidos index`, and blast-radius queries execute locally against the pulled `eidos/.cache/index.db`.

### Closest Merge-Base Snapshot Selection Algorithm

When pulling on a feature branch or ephemeral CI runner, clients avoid blindly falling back to `sha=latest` by resolving the closest compatible retained snapshot from `available_snapshots` (received from the missed `404` response or from `GET /v1/repos`):

1. Resolve `merge_base` locally via `git merge-base HEAD origin/<default_branch>`.
2. Filter `available_snapshots` to entries matching the client's compatible `schema_version` (comparing commit SHAs case-insensitively). If zero compatible snapshots remain, skip remote pull and build locally rather than downloading an incompatible schema.
3. Select the target SHA in strict priority order:
   1. **Exact match**: if `merge_base` is present in the compatible retained list, select `merge_base` (applies even when first-parent history is truncated on a shallow clone).
   2. **Newest cached ancestor**: walk `git rev-list --first-parent <merge_base>` and select the first commit present in the compatible retained list (handles fresh branches ahead of cache and coalesced commits).
   3. **Oldest compatible retained snapshot**: if no compatible retained snapshot appears in `merge_base`'s first-parent history (branch is strictly older than every retained snapshot), select the oldest compatible entry — the tail (`compatible[-1]`) of the server's newest → oldest `available_snapshots` list (ordered by `built_at DESC, id DESC`).
   4. **Shallow-clone fallback**: when local Git history is unavailable (e.g., `--depth 1` clone where `merge_base` is unknown or first-parent ancestry is empty after checking exact match), select the newest compatible retained snapshot (`compatible[0]`, or `sha=latest&schema_version=<ver>` when the compatible list is not yet fetched).
4. Fetch the selected snapshot with `GET /v1/repos/{repo_id}/index-snapshot?sha=<selected>&schema_version=<compatible_schema_version>&encoding=zstd` so multi-schema rows sharing the same `commit_sha` resolve unambiguously.

| Branch Position (`merge_base` vs retained `C` → `D` → `E`) | Selected Snapshot |
| :--- | :--- |
| Exact hit (`merge_base = D`) | `D` |
| Fresh branch ahead of cache (`merge_base = F`) | `E` (newest cached ancestor) |
| Coalesced commit (`merge_base = D1`, between `C` and `D`) | `C` (newest cached ancestor) |
| Stale branch (`merge_base = B`, older than `C`) | `C` (oldest compatible retained) |
| Shallow `--depth 1` clone | `latest` (or newest compatible) |

### Browse Retained Snapshots & Per-Branch Portals

Clients and UIs can list retained snapshots across branches without exposing internal object-storage keys or `portal_prefix`:

- `GET /v1/repos/{repo_id}/snapshots?branch=<name>&has_portal=true|false&limit=<1..100>` (`readOrAdminBearer`, default `limit=25`, `Cache-Control: no-store`) — enforces repo scope before lookup (`403`, `404` on missing/disabled repo) and returns `repo_id`, `default_branch`, `limit`, and newest-first `items` (`id`, `branch`, `commit_sha`, `is_latest`, `schema_version`, `embedding_schema_version`, `has_embeddings`, `built_at`, `has_portal`, `portal_built_at`, `portal_warning`).
- `POST /v1/repos/{repo_id}/portal/ticket` — accepts optional `{"branch": "<name>", "sha": "latest|<hex>"}`. When `sha` is omitted or `"latest"`, `branch` defaults strictly to `repo.default_branch`; when `sha` is pinned and `branch` is omitted, `repo.default_branch` wins ties. Returns `branch`, `commit_sha`, and `portal_built_at` alongside the signed ticket strictly pinned to `(repo_id, portal_prefix, expires_at)`.
- `GET /v1/repos/{repo_id}/portal` / `GET /v1/repos/{repo_id}/portal/{asset_path}` — accept optional `?branch=<name>&sha=<latest|hex>` (preserving validated query parameters on trailing-slash `302` redirects). For interactive browser browsing, prefer minting a ticket (`/v1/portal/{ticket}/`) so relative `./assets/*` URLs stay pinned to the exact branch and commit bundle without repeating query parameters.

### Warm Query Embeddings — `POST /v1/embed`

Allows developer workstations without local ONNX weights to embed semantic search queries through `api-index` -> `svc-embed`:

- Body limit: `256 KiB` (`413 Payload Too Large`).
- Request JSON:
  ```json
  {
    "texts": ["how are snapshots cached and verified?"],
    "is_query": true
  }
  ```
  (`1..16` texts, each `<= 16384` characters).
- Response JSON (`200 OK`):
  ```json
  {
    "model_id": "onnx-community/harrier-oss-v1-0.6b-ONNX",
    "embedding_dim": 1024,
    "embeddings_b64": ["<base64-float32-little-endian>"]
  }
  ```
  `model_id` and `embedding_dim` reflect the active `svc-embed` backend (`onnx-community/harrier-oss-v1-0.6b-ONNX` / `1024` for default `EMBED_BACKEND=harrier`, or the configured `EMBED_UPSTREAM_MODEL` and output dimension when running `EMBED_BACKEND=openai_compat`; configure `EMBED_UPSTREAM_DIMENSIONS=1024` or a `1024`-dim model for drop-in compatibility with `mchawa/eidos` `EMBEDDING_SCHEMA_VERSION=1`).
- Graceful degradation: returns `503 Service Unavailable` (with `Retry-After`) when embeddings are disabled or `svc-embed` is overloaded/warming up; clients fall back cleanly to BM25 + AST graph search.

---

## 3. Companion Follow-Up Guide for `mchawa/eidos`

Dockerfiles and CI currently pin **`eidos-ai==1.4.0`** for `worker-indexer`. `svc-embed` runs either Harrier ONNX directly via `onnxruntime`, `tokenizers`, and `numpy` (`EMBED_BACKEND=harrier`) or any OpenAI-compatible HTTP `/v1/embeddings` upstream via `httpx` + `orjson` (`EMBED_BACKEND=openai_compat`, zero `embed-worker` CLI needed in `mchawa/eidos`). `worker-indexer` already implements fail-open behavior so `eidos-factory` operates cleanly today and unlocks full remote doc embeddings immediately once the companion `mchawa/eidos` release lands.

### Follow-Up A: Remote HTTP Embedding in `eidos index semantic sync` (`worker-indexer`)

`apps/worker-indexer` runs plain `eidos-ai==1.4.0` with **zero local ONNX weights** and `HF_HUB_OFFLINE=1` + `EIDOS_NO_UPDATE_CHECK=1`. When `server_settings.enable_embeddings=true` and `EMBED_SERVICE_URL` is configured, it invokes `eidos index semantic sync --json` with:

| Env Var | Value Passed by `worker-indexer` |
| :--- | :--- |
| `EIDOS_SEMANTIC_REMOTE_EMBED_URL` | `{EMBED_SERVICE_URL}/v1/embed` |
| `EIDOS_SEMANTIC_REMOTE_EMBED_DOCS` | `true` |
| `EIDOS_INDEX_REMOTE_TOKEN` | `{EMBED_INTERNAL_TOKEN}` |
| `HF_HUB_OFFLINE` | `1` |
| `EIDOS_NO_UPDATE_CHECK` | `1` |

When `mchawa/eidos` honors these env vars, `eidos index semantic sync --json` batches changed chunks (`is_query: false`, up to 16 per request) against `POST {EIDOS_SEMANTIC_REMOTE_EMBED_URL}` with `Authorization: Bearer ${EIDOS_INDEX_REMOTE_TOKEN}` and writes vectors directly into `eidos/.cache/index.db`. Until that release is pinned, `worker-indexer` records a non-fatal `embedding_warning` and still publishes the complete AST/BM25 snapshot.

!!! note "Custom `context.index.token_env` Precedence (`mchawa/eidos` `feat/eidos-factory-integration`)"
    Repositories may declare a custom developer `context.index.token_env` (for example `MY_ORG_EIDOS_TOKEN`) inside `eidos/eidos.yaml`, whereas `worker-indexer` injects `EMBED_INTERNAL_TOKEN` solely via `EIDOS_INDEX_REMOTE_TOKEN`. Companion `mchawa/eidos` PR branch `feat/eidos-factory-integration` (commit `bbfe9486`) resolves this by preferring `EIDOS_INDEX_REMOTE_TOKEN` whenever `EIDOS_SEMANTIC_REMOTE_EMBED_URL` is set, ensuring authenticated `worker-indexer` -> `svc-embed` semantic sync works regardless of repo-level `token_env` once that companion release is published and pinned in `apps/worker-indexer/Dockerfile`.

### Follow-Up B: Developer CLI Snapshot Pull & Remote Query Embeddings

Companion `mchawa/eidos` client commands consuming `CTR-API-INDEX`:

- `eidos index pull` — reads `context.index.{remote_url,repo_id,token_env,encoding,auto_seed}` from `eidos/eidos.yaml`, resolves `merge_base` locally, requests `GET /v1/repos/{repo_id}/index-snapshot?sha=<merge_base>&schema_version=<ver>&encoding=zstd` with `If-None-Match` (falling back via `available_snapshots` from the `404` body or `GET /v1/repos` using the closest merge-base selection algorithm above when the requested SHA/schema misses), follows `302` redirects without forwarding `Authorization`, verifies `X-Eidos-Snapshot-Wire-Sha256` and `X-Eidos-Snapshot-Sha256`, atomically replaces `eidos/.cache/index.db`, and runs fast incremental `eidos index sync` for uncommitted local edits.
- `eidos index search --semantic` — when `context.semantic.remote_embed_url` or `context.index.remote_url` is configured and no local ONNX runtime is installed, embeds the query via `POST {remote_embed_url}` (`is_query: true`, defaulting to `{context.index.remote_url}/v1/embed`) and scores against vectors inside the pulled local `index.db` (failing open to BM25 + AST graph search if the remote embed endpoint is unavailable).
