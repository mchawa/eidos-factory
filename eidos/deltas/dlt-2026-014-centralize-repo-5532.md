---
type: delta/mutation
id: DLT-2026-014-CENTRALIZE-REPO-5532
title: "Centralize Repo Index Snapshots and Remote Harrier Embeddings"
status: proposed
vcs:
  branch: main
  base_commit: "bb2e436a5041f070cebe3cfe754a20fabdd3aaa7"
intent:
  kind: feature
  motivation: "Build canonical derived Eidos index snapshots (including Harrier ONNX spec_embeddings) once per (repo_id, commit_sha) in eidos-factory, distribute read-only snapshots to both developer laptops and worker sandboxes (manual `eidos index pull` plus automatic cold/stale seeding), and host a warm POST /v1/embed endpoint backed by an isolated eidos-ai[semantic] worker subprocess so neither devs nor sandboxes need local ONNX runtimes or ~716 MB (~682 MiB) of model weights."
mutations:
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Clarify DEC-SYS-SEPARATE-EXECUTION-PLANE to permit optional, fail-open remote index snapshot seeding and self-hosted deterministic embedding calls between mchawa/eidos clients and CNT-FACTORY-INDEX-SERVICE while keeping living-spec governance decoupled from LLM runtimes."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-SEPARATE-EXECUTION-PLANE"
      body:
        contains:
          - "snapshot"
          - "embedding"
  - operation: modify
    target: CNT-FACTORY-INDEX-SERVICE
    details: "Upgrade CNT-FACTORY-INDEX-SERVICE to build/serve immutable base index snapshots (compression.zstd + gzip fallback, optional S3-compatible SnapshotStore hook) and warm Harrier ONNX embeddings via an isolated /opt/eidos eidos-ai[semantic] stdio helper subprocess; declare contracts.provides: [CTR-FACTORY-INDEX-API] and record DEC-INDEX-SNAPSHOT-PLUS-REMOTE-EMBED, DEC-INDEX-REMOTE-DOC-EMBED-DEFAULT, DEC-INDEX-SPLIT-READ-TOKEN, and DEC-INDEX-ISOLATED-EMBED-SUBPROCESS (with rejected_alternatives)."
    expect:
      frontmatter:
        contracts.provides:
          - "CTR-FACTORY-INDEX-API"
        decisions.id:
          - "DEC-INDEX-SNAPSHOT-PLUS-REMOTE-EMBED"
          - "DEC-INDEX-REMOTE-DOC-EMBED-DEFAULT"
          - "DEC-INDEX-SPLIT-READ-TOKEN"
          - "DEC-INDEX-ISOLATED-EMBED-SUBPROCESS"
      body:
        contains:
          - "SnapshotStore"
          - "EmbeddingServer"
          - "INDEX_READ_TOKEN"
          - "eidos-ai[semantic]"
  - operation: add
    target: CMP-INDEX-SNAPSHOT-BUILDER
    details: "Add snapshot builder and store component in apps/index-service/src/index_service/services/snapshots.py managing configurable-depth git mirror refreshes, bounded LRU per-SHA worktree checkouts, eidos index sync --no-semantic (followed by eidos index semantic sync --model-dir <PATH> when embeddings are enabled, allowlisting EIDOS_SEMANTIC_MODEL_DIR if set), SQLite online backup export, stdlib compression.zstd / gzip compression, uncompressed + wire SHA-256 manifests, atomic publish keyed by (repo_id, commit_sha, schema_version, embedding_schema_version), and retention/LRU eviction."
    expect:
      frontmatter:
        container: "CNT-FACTORY-INDEX-SERVICE"
        source_path: "apps/index-service/src/index_service/services/snapshots.py"
      body:
        contains:
          - "SnapshotStore"
          - "FilesystemSnapshotStore"
          - "IndexSnapshotBuilder"
          - "SnapshotManifest"
  - operation: add
    target: CMP-INDEX-EMBEDDING-SERVER
    details: "Add warm Harrier ONNX embedding server component in apps/index-service/src/index_service/services/embeddings.py managing a persistent stdio JSON-lines worker subprocess launched from the isolated /opt/eidos eidos-ai[semantic] tool venv (shell=False, _minimal_index_env), keeping apps/index-service/pyproject.toml and uv.lock free of huggingface-hub/tokenizers/onnxruntime (preserving INV-POL-ZERO-LLM-SDKS) with bounded batch/text-length limits, concurrency semaphore, is_query=true|false formatting, and graceful 503 when disabled or weights are unavailable."
    expect:
      frontmatter:
        container: "CNT-FACTORY-INDEX-SERVICE"
        source_path: "apps/index-service/src/index_service/services/embeddings.py"
      body:
        contains:
          - "EmbeddingServer"
          - "EmbeddingServerError"
          - "is_query"
  - operation: modify
    target: CMP-INDEX-SERVICE-CLIENT
    details: "Extend ReadOnlyIndexService (apps/index-service/src/index_service/services/service.py) and build_index_http_app (apps/index-service/src/index_service/api/app.py) to route /v1/context and /v1/blast-radius against bounded LRU (repo_id, sha) worktree checkouts (404 when evicted), enforce split auth (INDEX_READ_TOKEN accepted on read/snapshot/embed endpoints and rejected with 403 on /rebuild; FACTORY_API_TOKEN accepted on control-plane endpoints including /rebuild), and expose GET /v1/repos/{repo_id}/index-snapshot, POST /v1/repos/{repo_id}/index-snapshot/rebuild, and POST /v1/embed (strictly zero upload/writeback routes)."
    expect:
      body:
        contains:
          - "CTR-FACTORY-INDEX-API"
          - "INDEX_READ_TOKEN"
          - "/v1/repos/{repo_id}/index-snapshot"
          - "/v1/embed"
  - operation: add
    target: CTR-FACTORY-INDEX-API
    details: "Define OpenAPI 3.1 contract (0.1.0) in apps/index-service/src/index_service/api/openapi.yaml covering /healthz, /v1/context, /v1/blast-radius, GET /v1/repos/{repo_id}/index-snapshot, POST /v1/repos/{repo_id}/index-snapshot/rebuild, and POST /v1/embed with integer repo_id (repos.id), little-endian L2-normalized float32 embedding_b64, uncompressed + wire SHA-256 headers, rebuild queue caps (429), and split INDEX_READ_TOKEN vs FACTORY_API_TOKEN auth."
    expect:
      frontmatter:
        version: "0.1.0"
        container: "CNT-FACTORY-INDEX-SERVICE"
        specification_file: "apps/index-service/src/index_service/api/openapi.yaml"
        protocol: "openapi"
      body:
        contains:
          - "/v1/repos/{repo_id}/index-snapshot"
          - "/v1/repos/{repo_id}/index-snapshot/rebuild"
          - "/v1/embed"
          - "INDEX_READ_TOKEN"
          - "X-Eidos-Snapshot-Wire-Sha256"
  - operation: modify
    target: CNT-FACTORY-FORGE-BROKER
    details: "Export PushEvent from packages/factory-core/src/factory_core/forge_broker/__init__.py and document it in ## Public Surface."
    expect:
      body:
        contains:
          - "PushEvent"
  - operation: modify
    target: CMP-FORGE-BROKER-PROTOCOL
    details: "Add PushEvent dataclass and verify_and_parse_push method to ForgeBroker protocol (ignoring tag refs and all-zero branch-deletion SHAs)."
    expect:
      body:
        contains:
          - "PushEvent"
          - "verify_and_parse_push"
  - operation: modify
    target: CMP-FORGE-BROKER-GITHUB
    details: "Implement verify_and_parse_push on GitHubForgeBroker verifying X-Hub-Signature-256 and parsing GitHub push events (branch refs only, ignoring refs/tags/* and all-zero deletion SHAs, extracting commit SHA and repository full_name)."
    expect:
      body:
        contains:
          - "verify_and_parse_push"
  - operation: modify
    target: CMP-FORGE-BROKER-GITLAB
    details: "Implement verify_and_parse_push on GitLabForgeBroker verifying X-Gitlab-Token, requiring object_kind == 'push' and X-Gitlab-Event: Push Hook (ignoring refs/tags/* and all-zero deletion SHAs, extracting after/checkout_sha and project path_with_namespace)."
    expect:
      body:
        contains:
          - "verify_and_parse_push"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Export build_index_snapshot in packages/factory-core/src/factory_core/cli.py and document it in ## Public Surface."
    expect:
      body:
        contains:
          - "build_index_snapshot"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Extend serve-index with --repo-id, --repo-clone-url, --git-token-env, --snapshot-dir, --enable-embeddings, --model-dir, --history-depth, --max-snapshots, --read-token-env, and --max-rebuild-queue; extend serve-intake with --index-service-url; extend dynamic multi-repo serve-worker (--repo optional) with --index-read-token-env (default INDEX_READ_TOKEN, for --runner local-docker) and --k8s-index-read-secret (wiring K8sRunConfig / LocalDockerRunner via sandboxes.py alongside existing --index-service-url); and add build-index-snapshot command for CI/CronJob/manual builds."
    expect:
      body:
        contains:
          - "CTR-FACTORY-CLI"
          - "0.15.0"
          - "build_index_snapshot"
          - "--read-token-env"
          - "--index-read-token-env"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.15.0 (sequenced after DLT-2026-021's 0.14.0) documenting serve-index snapshot/embedding/auth/git flags, serve-intake --index-service-url, serve-worker --index-read-token-env / --k8s-index-read-secret, and build-index-snapshot command."
    expect:
      frontmatter:
        version: "0.15.0"
      body:
        contains:
          - "build-index-snapshot"
          - "--snapshot-dir"
          - "--enable-embeddings"
          - "--history-depth"
          - "--read-token-env"
          - "--index-service-url"
          - "--index-read-token-env"
          - "--k8s-index-read-secret"
  - operation: modify
    target: CMP-RUNNER-LOCAL-DOCKER
    details: "Support optional pre-run read-only snapshot seeding into the detached clone's eidos/.cache/index.db (uncompressed SHA-256 verified, fail-open fallback), explicitly skip eidos/.cache/ in _sync_sandbox_worktree_to_host_clone so cached SQLite files never enter patch.diff, inject EIDOS_FACTORY_URL / read-only EIDOS_FACTORY_INDEX_TOKEN directly in _write_env_file (never via AdapterRequest.extra_env, keeping *_TOKEN forbidden in config/schema.py, and never FACTORY_API_TOKEN), and include EIDOS_FACTORY_INDEX_TOKEN in _redact_secrets_from_log / run_acp_fn secret redaction alongside cooperative cancel_event and ACP runner handling."
    expect:
      body:
        contains:
          - "index-snapshot"
          - "EIDOS_FACTORY_URL"
          - "EIDOS_FACTORY_INDEX_TOKEN"
          - "eidos/.cache"
  - operation: modify
    target: CMP-RUNNER-K8S
    details: "Support optional initContainer read-only snapshot pull into /workspace/eidos/.cache/index.db (SHA-256 verified, fail-open fallback), exclude eidos/.cache and eidos/.cache/** from both git ls-files and git diff in main_script so cached SQLite files/sidecars never enter /tmp/patch.diff, validate index_read_secret_name with _DNS_SUBDOMAIN_RE and 'control' rejection in both K8sRunConfig and build_k8s_job_manifest, inject optional EIDOS_FACTORY_URL / EIDOS_FACTORY_INDEX_TOKEN directly via explicit secretKeyRef referencing that non-control Secret, and add EIDOS_FACTORY_INDEX_TOKEN to request.json secret_env_keys inside KubernetesSandboxRunner.run() for eidos_acp_runner.py redaction (never via AdapterRequest.extra_env, never envFrom, never control-plane Secrets, never FACTORY_API_TOKEN), preserving INV-DEPLOY-ISOLATION."
    expect:
      body:
        contains:
          - "index-snapshot"
          - "EIDOS_FACTORY_URL"
          - "EIDOS_FACTORY_INDEX_TOKEN"
          - "secretKeyRef"
          - "eidos/.cache"
          - "index_read_secret_name"
  - operation: modify
    target: CMP-INTAKE-HTTP-APP
    details: "Wire optional index_service_url into create_intake_app using a dynamic PostgreSQL repo resolver (extending _resolve_dynamic_broker or adding a sibling helper returning RepoRecord so GitLab Push Hook webhooks never 404 when allowed_approvers is empty) and handle verified GitHub push and GitLab Push Hook events (via ForgeBroker.verify_and_parse_push) on the repository's configured default_branch to dispatch an idempotent, non-blocking POST /v1/repos/{repo_id}/index-snapshot/rebuild request using FACTORY_API_TOKEN (fail-open warning log on index-service unavailability)."
    expect:
      body:
        contains:
          - "index-snapshot/rebuild"
          - "verify_and_parse_push"
          - "Push Hook"
  - operation: modify
    target: CTR-FACTORY-INTAKE-API
    details: "Bump CTR-FACTORY-INTAKE-API to 0.6.0 (sequenced after DLT-2026-020's 0.5.0) documenting default-branch GitHub push and GitLab Push Hook webhook triggering of idempotent index snapshot rebuilds (declaring X-Gitlab-Event in apps/intake/src/intake/api/openapi.yaml)."
    expect:
      frontmatter:
        version: "0.6.0"
      body:
        contains:
          - "push"
          - "Push Hook"
          - "index-snapshot/rebuild"
  - operation: modify
    target: CAP-HOSTED-FACTORY-RUNTIME
    details: "Bump CAP-HOSTED-FACTORY-RUNTIME to 0.5.0 (sequenced after DLT-2026-021's 0.4.0) registering CMP-INDEX-SNAPSHOT-BUILDER, CMP-INDEX-EMBEDDING-SERVER, CTR-FACTORY-INDEX-API, and the five new index snapshot/embedding/push invariants."
    expect:
      frontmatter:
        version: "0.5.0"
        technical.components:
          - "CMP-INDEX-SNAPSHOT-BUILDER"
          - "CMP-INDEX-EMBEDDING-SERVER"
        technical.contracts:
          - "CTR-FACTORY-INDEX-API"
        technical.invariants.id:
          - "INV-INDEX-SNAPSHOT-IMMUTABLE-AND-VERIFIED"
          - "INV-INDEX-SNAPSHOT-NO-WORKER-WRITEBACK"
          - "INV-INDEX-EMBED-BOUNDED-AND-AUTH"
          - "INV-INDEX-SANDBOX-EGRESS-SCOPED"
          - "INV-INTAKE-PUSH-REBUILD-TRIGGER"
  - operation: add
    target: INV-INDEX-SNAPSHOT-IMMUTABLE-AND-VERIFIED
    details: "Bind immutable snapshot backup export, (repo_id, commit_sha, schema_version, embedding_schema_version) keying, uncompressed + wire SHA-256 verification, and retention eviction invariant."
    expect:
      frontmatter:
        rule: "SHA-256"
        test_binding: "apps/index-service/tests/test_index_snapshots.py::test_snapshot_backup_digest_keying_and_retention"
  - operation: add
    target: INV-INDEX-SNAPSHOT-NO-WORKER-WRITEBACK
    details: "Bind read-only snapshot serving and split-token invariant rejecting upload/PUT/PATCH/DELETE mutations, unsafe repo_id/sha traversal, INDEX_READ_TOKEN on /rebuild (403), and unauthenticated access (401)."
    expect:
      frontmatter:
        rule: "INDEX_READ_TOKEN"
        test_binding: "apps/index-service/tests/test_index_snapshots.py::test_snapshot_endpoints_reject_uploads_traversal_and_read_token_rebuild"
  - operation: add
    target: INV-INDEX-EMBED-BOUNDED-AND-AUTH
    details: "Bind POST /v1/embed Bearer auth (INDEX_READ_TOKEN / FACTORY_API_TOKEN), batch/byte/text-length caps, is_query handling, little-endian float32 base64 format, and graceful 503 fallback when Harrier ONNX weights are unavailable."
    expect:
      frontmatter:
        rule: "/v1/embed"
        test_binding: "apps/index-service/tests/test_index_embeddings.py::test_embed_endpoint_auth_batch_limits_and_fallback"
  - operation: add
    target: INV-INDEX-SANDBOX-EGRESS-SCOPED
    details: "Bind Kubernetes NetworkPolicy and manifest isolation allowing worker-sandbox egress to index-service TCP 8081 only (never 5432/7233/8080/8082), dedicated non-control index_read_secret_name Secret, non-depth-1 configurable history depth, model-weight mount/limits, and eidos/.cache exclusion from both LocalDockerRunner and KubernetesSandboxRunner patch extraction."
    expect:
      frontmatter:
        rule: "8081"
        test_binding: "tests/test_deploy_manifests.py::test_index_service_and_sandbox_snapshot_isolation"
  - operation: add
    target: INV-INTAKE-PUSH-REBUILD-TRIGGER
    details: "Bind verified default-branch GitHub push and GitLab Push Hook webhook dispatch of idempotent index-snapshot rebuilds, non-default-branch filtering, and fail-open behavior when index-service is unreachable."
    expect:
      frontmatter:
        rule: "verify_and_parse_push"
        test_binding: "apps/intake/tests/test_intake.py::test_intake_push_webhook_triggers_idempotent_rebuild"
---
# SpecDelta: Centralize Repo Index Snapshots and Remote Harrier Embeddings

## Problem Statement
Today `apps/index-service` runs read-only `eidos context` and `eidos index blast-radius` queries against a single static `--repo /repo` checkout cloned with `--depth 1` (`replicas: 2`, independent `emptyDir` mounts, no refresh on push, no `repo_id`/`commit_sha` keying, no snapshot or embedding API, and `REPO_CLONE_URL`/`GIT_AUTH_TOKEN` passed only to the `clone-repo` initContainer). Consequently:
1. Every developer laptop and worker sandbox must rebuild `eidos/.cache/index.db` cold from scratch.
2. Semantic retrieval (`spec_embeddings` + query encoding via Harrier ONNX) forces every developer laptop and sandbox to install `eidos-ai[semantic]` and download ~715.6 MB decimal (~682 MiB) of quantized model weights (`HARRIER_ARTIFACT_MANIFEST`: `model_quantized.onnx_data` 706,117,632 B + `tokenizer.json` 9,117,473 B + `model_quantized.onnx` 393,942 B + JSON configs), incurring 452–1,070 ms cold session startup and ~550 MB RSS per process.
3. Shallow `--depth 1` clones in `deploy/k8s/base/index-service.yaml` omit history required for `git_cochange_*` and `memory_freshness_cache`.
4. Separate `index-service` replicas with independent `emptyDir` mounts can drift onto different `main` commits depending on pod start time.

## Decisions Summary (Recorded on `CNT-FACTORY-INDEX-SERVICE` upon Apply)
To avoid `DUPLICATE_DECISION` during `eidos delta verify`, the four formal `decisions:` entries (including `rejected_alternatives`) live exclusively on `CNT-FACTORY-INDEX-SERVICE` when implemented:
- **`DEC-INDEX-SNAPSHOT-PLUS-REMOTE-EMBED`**: Immutable base `index.db` snapshots (Option 3) built once per `(repo_id, commit_sha, schema_version, embedding_schema_version)` plus warm `POST /v1/embed`. Both developers and workers pull read-only copies locally (manual `eidos index pull` **and** automatic cold/stale seeding when configured) with offline BM25 fallback.
- **`DEC-INDEX-REMOTE-DOC-EMBED-DEFAULT`**: `POST /v1/embed` accepts `is_query: true|false` from day one under strict batch/byte caps. Clients always embed queries remotely when configured and default to bounded inline remote doc embedding for locally edited specs (capped at `context.semantic.max_inline_refresh`, default `10`), with `context.semantic.remote_embed_docs: false` opt-out for query-only repos.
- **`DEC-INDEX-SPLIT-READ-TOKEN`**: Split a dedicated read-only `INDEX_READ_TOKEN` (stored in a non-control Secret, e.g., `eidos-factory-index-read-secrets`, never `FACTORY_API_TOKEN`) from `FACTORY_API_TOKEN` in **Phase 1**. `INDEX_READ_TOKEN` grants `GET /v1/repos/{repo_id}/index-snapshot`, `POST /v1/embed`, `POST /v1/context`, and `POST /v1/blast-radius`, and is rejected with HTTP `403` on `POST /v1/repos/{repo_id}/index-snapshot/rebuild` (and cannot authenticate `intake:8080` or `console-api:8082`). Per-developer OIDC/SSO is layered by `DLT-2026-016`.
- **`DEC-INDEX-ISOLATED-EMBED-SUBPROCESS`**: Install `eidos-ai[semantic]` solely in the isolated `/opt/eidos` CLI tool venv inside `apps/index-service/Dockerfile` and drive a persistent stdio JSON-lines helper (`eidos index embed-worker`, `shell=False`, `_minimal_index_env`) from `CMP-INDEX-EMBEDDING-SERVER`. This keeps `apps/index-service/pyproject.toml` and `uv.lock` completely free of `onnxruntime`, `tokenizers`, and `tokenizers`'s mandatory transitive dependency `huggingface-hub` — preserving `INV-POL-ZERO-LLM-SDKS` strictly without duplicating Harrier ONNX tokenization logic. *(Note explicitly that `/opt/eidos` contains `huggingface-hub` strictly as an unused transitive dependency of `tokenizers>=0.20.0,<2.0`; neither `eidos` nor `index_service`/`factory_core` imports it, and model downloads use pinned SHA-256 verification.)*

## Proposed Specification Changes
1. **New OpenAPI Contract (`CTR-FACTORY-INDEX-API` `0.1.0`)**:
   - Path parameter `repo_id`: positive integer (`int64`, matching PostgreSQL `repos.id` — avoids `/` slug ambiguity inside single-segment URL paths).
   - `GET /healthz` — liveness plus snapshot/embedding readiness metadata (`latest_sha` per `repo_id`, `embeddings_ready`, `schema_version`, `embedding_schema_version`).
   - `POST /v1/context` & `POST /v1/blast-radius` — read-only queries accepting `INDEX_READ_TOKEN` or `FACTORY_API_TOKEN`, extended with optional `repo_id` and `sha` parameters routed against bounded LRU `git worktree` checkouts matching retained snapshots (`404` when `sha` is evicted or unknown).
   - `GET /v1/repos/{repo_id}/index-snapshot?sha=<commit|latest>&encoding=<zstd|gzip>` — accepts `INDEX_READ_TOKEN` or `FACTORY_API_TOKEN`. Returns immutable snapshot stream with `X-Eidos-Commit-Sha`, `X-Eidos-Schema-Version`, `X-Eidos-Embedding-Schema-Version`, `X-Eidos-Snapshot-Sha256` (SHA-256 of **uncompressed** `index.db` bytes), `X-Eidos-Snapshot-Wire-Sha256` (SHA-256 of **compressed wire bytes**, immune to HTTP client auto-decompression), and explicit `Content-Type` + `X-Eidos-Snapshot-Encoding: zstd|gzip` (avoiding transparent `Content-Encoding` mismatch on HTTP clients). Defaults to `zstd` (Python 3.14 stdlib `compression.zstd`) with `gzip` fallback for Python `<3.14` clients. Returns `404` when unknown, `400` on invalid `repo_id`/`sha`. Zero `PUT`/`POST`/`DELETE` upload routes exist.
   - `POST /v1/repos/{repo_id}/index-snapshot/rebuild` — requires `FACTORY_API_TOKEN` exclusively (`INDEX_READ_TOKEN` rejected with `403`, missing/invalid token rejected with `401`). Accepts optional `{ "commit_sha": "..." }` (defaults to fetching remote `HEAD`). Idempotent/deduplicated per `(repo_id, commit_sha)`; returns `202` when queued, `200` if already built, and `429` when bounded rebuild queue (`max_rebuild_queue`, default `4`) is full.
   - `POST /v1/embed` — accepts `INDEX_READ_TOKEN` or `FACTORY_API_TOKEN`. Accepts `{ "texts": [...], "is_query": true|false }`, enforcing `max_batch_size` (default `16`), `max_text_chars` (default `16384`), and `max_body_bytes` (default `256 KiB` -> `413`). Returns `{ "model_id": "...", "embedding_dim": ..., "embeddings_b64": [...] }` where each item is base64-encoded little-endian L2-normalized `float32` vector bytes matching `eidos`'s `pack_embedding_f32`. Returns `503` when embeddings are disabled, worker is starting, or ONNX weights are absent so clients deterministically fall back to BM25.
2. **Snapshot Builder & Store (`CMP-INDEX-SNAPSHOT-BUILDER`)**:
   - Maintains a bare/mirror Git checkout using configured `REPO_CLONE_URL` / `GIT_AUTH_TOKEN` (passed to the `index-service` runtime container, not only `initContainer`) with configurable `--history-depth` (default `500`, matching `eidos` `cochange.window_commits`).
   - Maintains bounded LRU `git worktree` checkouts (capped at `max_snapshots`, default `5`) so `/v1/context` and `/v1/blast-radius` execute accurately against historical retained SHAs.
   - Runs `eidos index sync --no-semantic` first, and when `--enable-embeddings` is set runs `eidos index semantic sync --model-dir <PATH>` (avoiding double semantic sync since `eidos index sync` defaults to `--semantic`), using `shell=False` and `_minimal_index_env` (allowlisting `EIDOS_SEMANTIC_MODEL_DIR` if used).
   - Exports a consistent SQLite snapshot via `sqlite3.Connection.backup()` (never raw-copying active `-wal`/`-shm` sidecars), computes uncompressed + compressed SHA-256 digests, writes `SnapshotManifest` (`repo_id`, `commit_sha`, `schema_version`, `embedding_schema_version`, `model_id`, `sha256`, `zstd_wire_sha256`, `gzip_wire_sha256`, `byte_size`, `created_at`), and publishes atomically via temp file + rename.
   - Defines `SnapshotStore` protocol with `FilesystemSnapshotStore` (default for Compose / single-node PVC) and clean seam for an S3-compatible object store in multi-replica K8s. Enforces per-repo retention (`max_snapshots`, default `5`) + LRU eviction.
3. **Warm Embedding Server (`CMP-INDEX-EMBEDDING-SERVER`)**:
   - Spawns a persistent stdio JSON-lines worker (`eidos index embed-worker --model-dir <PATH>`) from the isolated `/opt/eidos` tool venv (`shell=False`, `_minimal_index_env`), serialized via `asyncio.Semaphore` with crash-restart backoff and graceful `503` when disabled or weights are absent.
   - Requires zero ML dependencies in `apps/index-service/pyproject.toml` or `uv.lock` (`INV-POL-ZERO-LLM-SDKS` preserved verbatim).
4. **ForgeBroker & Intake Push Trigger (`CMP-FORGE-BROKER-*`, `CMP-INTAKE-HTTP-APP`, `CTR-FACTORY-INTAKE-API` `0.6.0`)**:
   - Add `PushEvent` and `verify_and_parse_push` to `ForgeBroker` protocol, `GitHubForgeBroker` (`X-Hub-Signature-256`, `push`), and `GitLabForgeBroker` (`X-Gitlab-Token`, requiring both `object_kind == "push"` **and** `X-Gitlab-Event: Push Hook`, declaring `X-Gitlab-Event` in `apps/intake/src/intake/api/openapi.yaml` and `CTR-FACTORY-INTAKE-API` `0.6.0`), ignoring tag refs (`refs/tags/*`) and all-zero branch-deletion SHAs (`0000...`).
   - Extend `create_intake_app` and `serve-intake --index-service-url` (extending `_resolve_dynamic_broker` or adding a sibling helper returning the matched `RepoRecord` with `id` and `default_branch`, and ensuring GitLab `Push Hook` events do not 404 when `allowed_approvers` is empty) to dispatch idempotent, non-blocking `POST /v1/repos/{repo_id}/index-snapshot/rebuild` requests using `FACTORY_API_TOKEN`; failures log a warning and return `202`/`200` (fail-open).
5. **Runner & Deployment Topology (`CMP-RUNNER-LOCAL-DOCKER`, `CMP-RUNNER-K8S`, K8s/Compose)**:
   - `LocalDockerRunner`: optional read-only snapshot pull into detached clone `eidos/.cache/index.db` (verifying uncompressed `X-Eidos-Snapshot-Sha256`, fail-open fallback), **explicitly exclude `eidos/.cache/` inside `_sync_sandbox_worktree_to_host_clone`** so a target repo lacking `eidos/.cache/` in `.gitignore` never leaks SQLite cache bytes into `patch.diff`, inject `EIDOS_FACTORY_URL` + read-only `EIDOS_FACTORY_INDEX_TOKEN` directly inside `_write_env_file` (never via `AdapterRequest.extra_env`, preserving `*_TOKEN` in `config/schema.py`), and redact `EIDOS_FACTORY_INDEX_TOKEN` via `_redact_secrets_from_log` and `run_acp_fn` (`secret_values`/`secret_env_keys`).
   - `KubernetesSandboxRunner`: optional `initContainer` read-only snapshot pull into `/workspace/eidos/.cache/index.db`, **exclude `eidos/.cache` and `eidos/.cache/**` from both `git ls-files` and `git diff` in `main_script`** (preventing binary SQLite files/sidecars from blowing past `max_log_bytes` or failing Stage 2 UTF-8 patch validation), validate `index_read_secret_name` with `_DNS_SUBDOMAIN_RE` and `"control"` rejection in both `K8sRunConfig` and `build_k8s_job_manifest`, inject optional `EIDOS_FACTORY_URL` / `EIDOS_FACTORY_INDEX_TOKEN` directly via explicit `secretKeyRef` referencing that dedicated non-control Secret, and include `EIDOS_FACTORY_INDEX_TOKEN` in `request.json`'s `secret_env_keys` inside `KubernetesSandboxRunner.run()` for `/opt/eidos/bin/eidos_acp_runner.py` output redaction (never via `AdapterRequest.extra_env`, never `envFrom`, never control-plane Secrets, never `FACTORY_API_TOKEN`).
   - Kubernetes `index-service.yaml` & `worker.yaml`: use `replicas: 1` on `index-service` with a `ReadWriteOnce` PVC for `/snapshots` and `/models` (documenting `ReadWriteMany` or S3-compatible `SnapshotStore` overlay for `replicas >= 2`), add explicit `sizeLimit` on `repo-mirror`, `tmp`, and writable `/home/factory` (if caches touch `$HOME`) `emptyDir` volumes, provision Harrier weights (`~716 MB` decimal / `~682 MiB`) via initContainer or mounted PVC under `--model-dir` (compatible with `readOnlyRootFilesystem: true`), pass `REPO_CLONE_URL` / optional `GIT_AUTH_TOKEN` / `INDEX_READ_TOKEN` / `FACTORY_API_TOKEN` to the runtime container, raise `limits.memory` to `>=2Gi` with explicit `ephemeral-storage` limit, and wire `--index-read-token-env` (for `--runner local-docker`, default `INDEX_READ_TOKEN`) and `--k8s-index-read-secret` alongside existing `--index-service-url` in `deploy/k8s/base/worker.yaml` (note `serve-worker` runs dynamically multi-repo with `--repo` optional per `DLT-2026-021`).
   - Kubernetes `networkpolicy.yaml`: add explicit `index-service:8081` TCP egress rule to `worker-sandbox-egress` and `worker-sandbox` peer to `index-service-ingress` (keeping `5432`/`7233`/`8080`/`8082` blocked); note extending `index-service-egress` when using private Git or S3-compatible endpoints.
   - Docker Compose (`deploy/compose/docker-compose.yml` running `postgres:18-alpine`, `migrate` executing `db-upgrade`, `temporal`, `temporal-ui` on `:8233`, `intake` on `:8080`, `index-service` on `:8081`, `console-api` on `:8082`, `console` on `:3000`): add optional `INDEX_READ_TOKEN`, `REPO_CLONE_URL`, and `INDEX_ENABLE_EMBEDDINGS` env vars and `.env.example` entries.
6. **CLI & Invariants (`CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI` `0.15.0`, `CAP-HOSTED-FACTORY-RUNTIME` `0.5.0`)**:
   - Extend `serve-index`, `serve-intake`, and `serve-worker`, add `build-index-snapshot`, and bind all five new `INV-*` invariants.

## Cross-Repo Contract: Required Companion SpecDelta in `mchawa/eidos`
This SpecDelta governs `eidos-factory` only; upstream `mchawa/eidos` entity IDs are excluded from `mutations:` so `eidos-factory`'s `eidos delta verify` resolves strictly against `eidos-factory/eidos/`. A companion SpecDelta in `mchawa/eidos` should implement:
1. **Optional Remote Config**: `context.index.remote_url` (or `EIDOS_FACTORY_URL`), `context.semantic.remote_embed_url` (defaulting to `<remote_url>/v1/embed`), `context.semantic.remote_embed_docs` (default `true`, bounded by `max_inline_refresh`), and `EIDOS_FACTORY_INDEX_TOKEN` env var (dedicated read-only token, never stored in `eidos.yaml` or Git).
2. **Snapshot Pull + Auto-Seed**: Explicit `eidos index pull [--sha SHA]` **plus** automatic cold/stale seeding when `remote_url` is configured and `eidos/.cache/index.db` is missing (or older than `main` merge-base). Negotiates `encoding=zstd` (Python `>=3.14` stdlib `compression.zstd`) or `encoding=gzip` (Python `<3.14`), verifies `X-Eidos-Snapshot-Wire-Sha256` and uncompressed `X-Eidos-Snapshot-Sha256`, checks `SCHEMA_VERSION` / `EMBEDDING_SCHEMA_VERSION` compatibility, swaps atomically under `index.db.lock`, and falls back silently to local rebuild when offline/unreachable.
3. **Content-Hash Warm-Start (`public_surface_cache`)**: Add a `sha256` column/check to `public_surface_cache` so unpacked snapshots whose timestamps differ from a fresh clone avoid re-parsing unchanged source files (`spec_embeddings` is already reused via `content_sha256`).
4. **Model-Dir Override, Remote Embedding Client & Stdio Worker**: Add `--model-dir <PATH>` / `EIDOS_SEMANTIC_MODEL_DIR` override, `eidos index embed-worker --model-dir <PATH>` (persistent stdio JSON-lines loop for `is_query=true|false`, emitting base64 little-endian `float32` via `pack_embedding_f32`), and optional HTTP client hook inside `encode_semantic_query`, `sync_spec_embeddings` (capped at `max_inline_refresh`), and `memory/overlaps.py`, strictly falling back to FTS5 BM25 on timeout, `503`, or network failure.
5. **Policy Alignment**: Update `mchawa/eidos`'s `POL-ZERO-AI-CALL-DEPENDENCY` wording to clarify that an optional, user-configured self-hosted deterministic Harrier ONNX endpoint is permitted while third-party LLM/AI APIs remain prohibited.

## Security & Trust Boundary
- **Split Read vs Control Token (`DEC-INDEX-SPLIT-READ-TOKEN`)**: `FACTORY_API_TOKEN` is never forwarded to developer laptops or worker sandboxes (preserving `FORBIDDEN_SANDBOX_ENV_KEYS` / `*_TOKEN` in `config/schema.py`, `"control"` rejection in `k8s_runner.py`, and `secret_refs` checks in `tests/test_deploy_manifests.py`). Read-only `INDEX_READ_TOKEN` lives in a dedicated non-control Secret, receives HTTP `403` on `/rebuild`, and cannot authenticate `intake:8080` or `console-api:8082`.
- **Zero Worker Writeback**: Sandboxes only pull read-only snapshots (`GET`); no upload/writeback routes exist.
- **Digest & Path Safety**: Strict allowlist regexes validate `repo_id` (positive `int64`) and `commit_sha` (hex) before filesystem/store access; both wire and uncompressed SHA-256 digests are verified; `eidos` CLI subprocesses receive `_minimal_index_env` only.
- **Zero LLM SDKs (`POL-ZERO-LLM-SDKS`)**: `apps/index-service/pyproject.toml` and `uv.lock` contain zero `onnxruntime`, `tokenizers`, `huggingface-hub`, or LLM SDK dependencies; `eidos-ai[semantic]` is isolated in `/opt/eidos` inside `apps/index-service/Dockerfile`.
- **Service Isolation (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`)**: Zero sibling app imports across `apps/{intake,index-service,console-api,worker}`.

## Sequencing & Dependencies
- **`DLT-2026-013`, `DLT-2026-018`, `DLT-2026-019`, `DLT-2026-020`, `DLT-2026-021`, `DLT-2026-022`**: Already applied on `main` (`bb2e436`).
- **Sequencing with remaining proposed deltas**: Apply **`DLT-2026-014` first** (before `DLT-2026-016` and `DLT-2026-017`): `CTR-FACTORY-CLI` `0.15.0`, `CTR-FACTORY-INTAKE-API` `0.6.0`, `CAP-HOSTED-FACTORY-RUNTIME` `0.5.0`, `CTR-FACTORY-INDEX-API` `0.1.0`.
- **Eidos CLI Version Pin Rollout**: Once the companion `mchawa/eidos` release ships, bump the uniform `eidos-ai==1.2.0` pin together across `apps/index-service/Dockerfile` (with `[semantic]` extra), `apps/intake/Dockerfile`, `apps/console-api/Dockerfile`, `apps/worker/Dockerfile`, `apps/worker/Dockerfile.sandbox`, `.agents/environment.json`, `.devcontainer/post-create.sh`, `.github/workflows/eidos-drift.yml`, and assertions in `tests/test_deploy_manifests.py`.

## Non-Goals
- No live remote SQLite/PostgreSQL replacement for local `eidos/.cache/index.db`.
- No snapshot upload/writeback from developer laptops or worker sandboxes into `eidos-factory`.
- No per-branch or uncommitted working-tree indexing inside `eidos-factory` (handled locally via incremental dirty sync).
- No OIDC/SSO per-developer token issuance in this delta (layered by `DLT-2026-016`).
- No LLM gateway proxy (`DEC-SYS-NO-AI-GATEWAY`) or `transformers`/`huggingface-hub` inside `eidos-factory` workspace `pyproject.toml`/`uv.lock` (`POL-ZERO-LLM-SDKS`).
- No modification to `packages/factory-core/src/factory_core/db/` or PostgreSQL schema migrations (`CNT-FACTORY-DB` remains queue/config/operational state only).

## Implementation Plan
1. **Snapshot Builder & Store (`CMP-INDEX-SNAPSHOT-BUILDER`)**: Implement `apps/index-service/src/index_service/services/snapshots.py` (`SnapshotManifest`, `SnapshotStore`, `FilesystemSnapshotStore`, `IndexSnapshotBuilder`) with configurable history depth, bounded LRU `git worktree` checkouts, `eidos index sync --no-semantic` followed by `eidos index semantic sync --model-dir <PATH>` when embeddings are enabled (allowlisting `EIDOS_SEMANTIC_MODEL_DIR` if used), SQLite `backup()`, stdlib `compression.zstd` + `gzip`, uncompressed + wire SHA-256 digests, atomic publish, and retention/LRU eviction.
2. **Isolated Embedding Server (`CMP-INDEX-EMBEDDING-SERVER`)**: Implement `apps/index-service/src/index_service/services/embeddings.py` (`EmbeddingServer`, `EmbeddingServerError`) managing the persistent stdio `eidos index embed-worker` subprocess from `/opt/eidos` (`shell=False`, `_minimal_index_env`), bounded batch/text/body caps, `is_query=true|false`, concurrency semaphore, crash-restart backoff, and graceful `503`.
3. **HTTP API, OpenAPI Contract & Image (`CMP-INDEX-SERVICE-CLIENT`, `CTR-FACTORY-INDEX-API`, `CNT-FACTORY-INDEX-SERVICE`)**: Update `apps/index-service/src/index_service/services/service.py` and `apps/index-service/src/index_service/api/app.py`, author `apps/index-service/src/index_service/api/openapi.yaml` (`0.1.0`), and export symbols from `apps/index-service/src/index_service/__init__.py` (covered via parent `CNT-FACTORY-INDEX-SERVICE`). Update `apps/index-service/Dockerfile` (covered via parent `CNT-FACTORY-INDEX-SERVICE`) to install `"eidos-ai[semantic]==<ver>"` (shell-quoted) in `/opt/eidos` — **do not** add `eidos-ai[semantic]` to `apps/index-service/pyproject.toml` or `uv.lock`.
4. **ForgeBroker & Intake Push Trigger (`CNT-FACTORY-FORGE-BROKER`, `CMP-FORGE-BROKER-PROTOCOL`, `CMP-FORGE-BROKER-GITHUB`, `CMP-FORGE-BROKER-GITLAB`, `CMP-INTAKE-HTTP-APP`, `CTR-FACTORY-INTAKE-API`)**: Add `PushEvent` and `verify_and_parse_push` under `packages/factory-core/src/factory_core/forge_broker/{base,github,gitlab}.py` and export `PushEvent` in `__init__.py` (updating `CNT-FACTORY-FORGE-BROKER` `## Public Surface`). Wire default-branch push / `Push Hook` dispatch into `apps/intake/src/intake/api/app.py` (reusing DB `RepoRecord` lookup) and `apps/intake/src/intake/api/openapi.yaml` (`0.6.0`, declaring `X-Gitlab-Event`; `CNT-FACTORY-INTAKE` covered via `CMP-INTAKE-HTTP-APP` and `CTR-FACTORY-INTAKE-API`).
5. **CLI Wiring (`CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI`)**: Update `packages/factory-core/src/factory_core/cli.py` to extend `serve-index` (`--repo-id`, `--repo-clone-url`, `--git-token-env`, `--snapshot-dir`, `--enable-embeddings`, `--model-dir`, `--history-depth`, `--max-snapshots`, `--read-token-env`, `--max-rebuild-queue`), extend `serve-intake` (`--index-service-url`), extend dynamic multi-repo `serve-worker` (`--index-read-token-env`, `--k8s-index-read-secret`, forwarding into `K8sRunConfig`/`LocalDockerRunner` via `apps/worker/src/worker/services/sandboxes.py` — update `CMP-WORKFLOW-WORKER` or parent `CNT-FACTORY-WORKFLOWS` if constructor signatures change), and add `build_index_snapshot` / `build-index-snapshot` (updating `CNT-FACTORY-CLI` `## Public Surface`).
6. **Sandbox Runners & Deployment Manifests (`CMP-RUNNER-LOCAL-DOCKER`, `CMP-RUNNER-K8S`)**: Update `packages/factory-core/src/factory_core/runner/docker_runner.py` (skipping `eidos/.cache/` in `_sync_sandbox_worktree_to_host_clone`, injecting `EIDOS_FACTORY_URL`/`EIDOS_FACTORY_INDEX_TOKEN` directly in `_write_env_file`, preserving `cancel_event`, and redacting `EIDOS_FACTORY_INDEX_TOKEN` via `_redact_secrets_from_log` and `run_acp_fn`) and `packages/factory-core/src/factory_core/runner/k8s_runner.py` (excluding `eidos/.cache` and `eidos/.cache/**` from both `git ls-files` and `git diff` in `main_script`, validating `index_read_secret_name` with `_DNS_SUBDOMAIN_RE` and `"control"` rejection in both `K8sRunConfig` and `build_k8s_job_manifest`, direct `secretKeyRef`, adding `EIDOS_FACTORY_INDEX_TOKEN` to `secret_env_keys` inside `KubernetesSandboxRunner.run()` for `eidos_acp_runner.py` redaction, never via `AdapterRequest.extra_env`; `CNT-FACTORY-RUNNER` covered via both components). Update `deploy/k8s/base/{index-service,worker,intake,configmap,secret.example,worker-sandbox-template,networkpolicy}.yaml`, `deploy/compose/docker-compose.yml`, and `deploy/compose/.env.example`, plus coordinated `eidos-ai` version bumps across all 5 Python Dockerfiles, `.agents/environment.json`, `.devcontainer/post-create.sh`, and `.github/workflows/eidos-drift.yml` (adapting `tests/test_deploy_manifests.py` literal `"eidos-ai==1.2.0"` assertions for `"eidos-ai[semantic]==<ver>"`).
7. **Specs, Tests & Gates (`SYS-EIDOS-FACTORY`, `CAP-HOSTED-FACTORY-RUNTIME`, `INV-*`)**:
   - Update `eidos/system.md`, `eidos/architecture/containers/factory-index-service.md` (with the four `DEC-INDEX-*` decisions), and `eidos/domains/orchestration/capabilities/hosted-factory-runtime.md` (`0.5.0`).
   - Add `apps/index-service/tests/test_index_snapshots.py::test_snapshot_backup_digest_keying_and_retention` (`INV-INDEX-SNAPSHOT-IMMUTABLE-AND-VERIFIED`) and `apps/index-service/tests/test_index_snapshots.py::test_snapshot_endpoints_reject_uploads_traversal_and_read_token_rebuild` (`INV-INDEX-SNAPSHOT-NO-WORKER-WRITEBACK`).
   - Add `apps/index-service/tests/test_index_embeddings.py::test_embed_endpoint_auth_batch_limits_and_fallback` (`INV-INDEX-EMBED-BOUNDED-AND-AUTH`).
   - Add `apps/intake/tests/test_intake.py::test_intake_push_webhook_triggers_idempotent_rebuild` (`INV-INTAKE-PUSH-REBUILD-TRIGGER`).
   - Update `tests/test_deploy_manifests.py` (`idx_allowed`, `secret_refs`, `eidos-ai` pin assertions) and add `tests/test_deploy_manifests.py::test_index_service_and_sandbox_snapshot_isolation` (`INV-INDEX-SANDBOX-EGRESS-SCOPED`), keeping `tests/test_policy_zero_llm_sdks.py` (`INV-POL-ZERO-LLM-SDKS`) and `tests/test_no_cross_service_imports.py` (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`) green and preserving `>=90%` coverage.
   - Run `eidos delta verify DLT-2026-014`, fresh adversarial diff review, `eidos delta apply DLT-2026-014`, and final `eidos drift --uncommitted --json`.
