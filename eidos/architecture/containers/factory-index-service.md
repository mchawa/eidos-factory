---
type: tech/container
id: CNT-FACTORY-INDEX-SERVICE
title: "DB-Free Multi-Repo Index Snapshot, Warm Embedding & Context Service"
status: active
container_type: service
runtime: "Python 3.14 / Starlette / Eidos CLI (/opt/eidos)"
source_path: "apps/index-service/src/index_service"
domain: DOM-ORCHESTRATION
tier: service

contracts:
  provides:
    - "CTR-FACTORY-INDEX-API"
  consumes: []

decisions:
  - id: DEC-INDEX-SNAPSHOT-PLUS-REMOTE-EMBED
    title: "Serve Immutable Per-SHA SQLite Index Snapshots Alongside Warm POST /v1/embed"
    decision: "Build canonical derived Eidos SQLite index.db snapshots once per (repo_id, commit_sha, schema_version, embedding_schema_version), serve read-only zstd/gzip streams with uncompressed and wire SHA-256 verification headers, and expose a warm POST /v1/embed endpoint so developer laptops and worker sandboxes pull local copies (eidos index pull and cold auto-seed) while keeping offline BM25 fallback."
    rationale: "Eliminates redundant per-developer and per-sandbox AST/embedding rebuilds without introducing a live remote database dependency or breaking offline local Eidos queries."
    rejected_alternatives:
      - option: "Replace local eidos/.cache/index.db with a live remote PostgreSQL/SQLite query RPC for every lookup"
        reason_rejected: "Adds network latency to every developer/sandbox query, breaks offline work, and cannot reflect uncommitted local working-tree edits."
      - option: "Allow worker sandboxes or developer laptops to upload rebuilt snapshots back to index-service"
        reason_rejected: "Opens a cache-poisoning attack vector from untrusted sandboxes into shared index artifacts."
  - id: DEC-INDEX-REMOTE-DOC-EMBED-DEFAULT
    title: "Support Both Query and Bounded Document Embeddings on POST /v1/embed With Query-Only Client Default"
    decision: "Accept is_query: true|false on POST /v1/embed under strict batch (max 16 texts), text length (max 16384 chars), and body size (256 KiB) caps while upstream mchawa/eidos defaults to query-only remote embeddings (context.semantic.remote_embed_docs: false, paired with context.index.remote_url, context.index.repo_id, and EIDOS_INDEX_REMOTE_TOKEN) with opt-in bounded inline doc refresh."
    rationale: "Covers both low-latency query encoding and bounded dirty-spec re-embedding on a single endpoint while preventing accidental bulk indexing floods from client machines."
    rejected_alternatives:
      - option: "Restrict POST /v1/embed strictly to query strings and forbid document embedding"
        reason_rejected: "Prevents opt-in inline semantic refresh for developers editing a handful of local specs without installing local ONNX weights."
      - option: "Enable unbounded automatic document re-embedding from all clients by default"
        reason_rejected: "Risks saturating the single warm CPU/ONNX worker subprocess during large branch checkouts or rebases."
  - id: DEC-INDEX-SPLIT-READ-TOKEN
    title: "Split Dedicated Read-Only INDEX_READ_TOKEN From Control-Plane FACTORY_API_TOKEN"
    decision: "Authenticate developer laptops and worker sandboxes using a dedicated read-only INDEX_READ_TOKEN (stored in non-control Kubernetes Secret eidos-factory-index-read-secrets, never FACTORY_API_TOKEN) that grants GET /v1/repos, GET /v1/repos/{repo_id}/index-snapshot, POST /v1/embed, POST /v1/context, and POST /v1/blast-radius, while rejecting INDEX_READ_TOKEN with HTTP 403 on POST /v1/repos/{repo_id}/index-snapshot/rebuild and GET/PUT /v1/admin/config."
    rationale: "Enforces least privilege so compromised worker sandboxes or shared developer read tokens can never trigger rebuild storms, mutate index-service config, submit tickets on intake:8080, or access console-api:8082."
    rejected_alternatives:
      - option: "Reuse FACTORY_API_TOKEN for worker sandboxes and developer snapshot pulls"
        reason_rejected: "Exposes full control-plane ticket dispatch, approval, and console mutation authority to untrusted sandboxes and laptops."
      - option: "Leave index-service snapshot and embedding endpoints unauthenticated on the cluster network"
        reason_rejected: "Fails open against lateral pod access and cannot protect private repository metadata or compute-bounded embedding endpoints."
  - id: DEC-INDEX-ISOLATED-EMBED-SUBPROCESS
    title: "Isolate Harrier ONNX Semantic Dependencies Inside /opt/eidos Stdio Worker Subprocess"
    decision: "Install eidos-ai[semantic]==1.2.0 exclusively inside /opt/eidos in apps/index-service/Dockerfile and drive a single shared persistent stdio JSON-lines worker subprocess (eidos index embed-worker --model-dir <PATH>, shell=False, allowlisted minimal env) across all repositories."
    rationale: "Keeps apps/index-service/pyproject.toml and root uv.lock completely free of huggingface-hub, tokenizers, and onnxruntime (preserving INV-POL-ZERO-LLM-SDKS) while keeping Harrier ONNX weights warm in memory across multi-repo requests."
    rejected_alternatives:
      - option: "Add onnxruntime, tokenizers, and huggingface-hub directly to apps/index-service/pyproject.toml"
        reason_rejected: "Violates POL-ZERO-LLM-SDKS / INV-POL-ZERO-LLM-SDKS and bloats the workspace Python dependency closure."
      - option: "Spawn a fresh one-shot Python process per POST /v1/embed request"
        reason_rejected: "Incurs multi-second ONNX model reload latency on every semantic search query."
  - id: DEC-INDEX-DB-FREE-ADMIN-PUSH
    title: "Keep Index Service PostgreSQL-Free With Control-Plane PUT /v1/admin/config Sync and Atomic File Persistence"
    decision: "Keep CNT-FACTORY-INDEX-SERVICE 100% PostgreSQL-free (zero DATABASE_URL, TCP 5432 blocked in Kubernetes NetworkPolicy). In UI-configured deployments (both Remote Index Only and Full Software Factory), console-api persists multi-repo and remote_index_config state in PostgreSQL 18 (migration 0006) and pushes sanitized config (env-var refs only, zero raw secrets) via PUT /v1/admin/config (FACTORY_API_TOKEN only), which index-service persists atomically to <snapshot_dir>/admin_config.json (0o600) for restart recovery; headless --repos-config and single-repo CLI flags also work without PostgreSQL or UI."
    rationale: "Minimizes index-service blast radius as the sole service reachable from untrusted worker sandboxes (TCP 8081 only) while giving operators full UI-managed multi-repo configuration and restart durability."
    rejected_alternatives:
      - option: "Grant index-service direct DATABASE_URL read/write access to PostgreSQL"
        reason_rejected: "Widens the trust boundary of a sandbox-reachable service by exposing control-plane operational state and database credentials."
      - option: "Require manual YAML ConfigMap edits and pod restarts to add or update indexed repositories"
        reason_rejected: "Prevents zero-downtime UI-driven onboarding in Remote Index Only and Full Software Factory modes."
---
# Container: DB-Free Multi-Repo Index Snapshot, Warm Embedding & Context Service

## Architectural Boundary
DB-free service-tier HTTP container (`eidos-factory serve-index`, default port `8081`, packaged via `apps/index-service/Dockerfile` with `"eidos-ai[semantic]==1.2.0"` isolated in `/opt/eidos`) providing `CTR-FACTORY-INDEX-API`. Combines three responsibilities behind split Bearer auth (`INDEX_READ_TOKEN` read/query/embed vs `FACTORY_API_TOKEN` admin/rebuild):

1. **Multi-Repo Snapshot Builder & Store (`CMP-INDEX-SNAPSHOT-BUILDER`)**: Manages configurable-depth Git mirrors, bounded LRU per-SHA `git worktree` checkouts, `eidos index sync --no-semantic` (+ `eidos index semantic sync --model-dir` when enabled), SQLite online backup export, `zstd`/`gzip` compression, uncompressed + wire SHA-256 manifests (`SnapshotStore` / `FilesystemSnapshotStore`), retention eviction, atomic `<snapshot_dir>/admin_config.json` persistence for `/v1/admin/config` pushes, direct `POST /webhooks/github` and `POST /webhooks/gitlab` push triggers, and optional `git ls-remote` polling.
2. **Warm Harrier ONNX Embedding Server (`CMP-INDEX-EMBEDDING-SERVER`)**: Runs one shared persistent `/opt/eidos` stdio JSON-lines worker (`EmbeddingServer`) for `POST /v1/embed` with strict batch/character/body limits and graceful `503` degradation when disabled or weights are unavailable.
3. **Read-Only Context & Blast-Radius Queries (`CMP-INDEX-SERVICE-CLIENT`)**: Executes sanitized `eidos context --json` and `eidos index blast-radius --json` async subprocesses (`shell=False`, allowlisted minimal env stripping secrets, `asyncio.Semaphore`, injection/traversal guards) routed against single-repo checkouts or multi-repo `(repo_id, sha)` worktrees.

Never connects to PostgreSQL, never accepts snapshot uploads/writebacks, and keeps workspace `pyproject.toml`/`uv.lock` free of ML/LLM SDKs (`POL-ZERO-LLM-SDKS`).

## Public Surface
- `BlastConfidence`
- `ContextTier`
- `DEFAULT_EMBED_TIMEOUT_SECONDS`
- `DEFAULT_HISTORY_DEPTH`
- `DEFAULT_MAX_CONCURRENT_EMBEDS`
- `DEFAULT_MAX_EMBED_BATCH_SIZE`
- `DEFAULT_MAX_EMBED_TEXT_CHARS`
- `DEFAULT_MAX_INDEX_BODY_BYTES`
- `DEFAULT_MAX_REBUILD_QUEUE`
- `DEFAULT_MAX_SNAPSHOTS`
- `DEFAULT_MAX_WORKTREES_PER_REPO`
- `DEFAULT_SNAPSHOT_TIMEOUT_SECONDS`
- `EmbeddingServer`
- `EmbeddingServerError`
- `FilesystemSnapshotStore`
- `IndexServiceError`
- `IndexSnapshotBuilder`
- `ReadOnlyIndexService`
- `RepoIndexConfig`
- `SnapshotManifest`
- `SnapshotStore`
- `build_index_http_app`
- `default_clone_url_for_repo`
- `load_repos_config_file`
- `validate_clone_url`
- `validate_env_var_ref`
