---
type: delta/mutation
id: DLT-2026-014-CENTRALIZE-REPO-5532
title: "Centralize Repo Index Snapshots, Remote Harrier Embeddings, and Standalone Remote Index Mode"
status: applied
vcs:
  branch: main
  base_commit: "67c4ddcd02efe21ca573afedb29069dfaad76d21"
intent:
  kind: feature
  motivation: "Build canonical derived Eidos index snapshots (including Harrier ONNX spec_embeddings) once per (repo_id, commit_sha) across multiple repositories in eidos-factory, distribute read-only snapshots to both developer laptops and worker sandboxes, host a warm POST /v1/embed endpoint via an isolated /opt/eidos stdio worker subprocess, support direct GitHub/GitLab push webhooks and optional polling on index-service, and offer a first-class UI-configured 'Remote Index Only' deployment mode (zero Temporal, zero workers, zero LLM keys) alongside Full Software Factory mode."
mutations:
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Clarify DEC-SYS-SEPARATE-EXECUTION-PLANE to permit optional fail-open remote index snapshot seeding and self-hosted deterministic embedding calls between mchawa/eidos clients and CNT-FACTORY-INDEX-SERVICE, and document standalone Remote Index Only deployment mode (zero Temporal/workers/LLM keys)."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-SEPARATE-EXECUTION-PLANE"
      body:
        contains:
          - "snapshot"
          - "embedding"
          - "Remote Index Only"
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Add Alembic revision 0006 wrapping migrations/006_remote_index_config.sql (factory_settings.deployment_mode, factory_settings.remote_index_config JSONB, repos.index_enabled, repos.index_history_depth, repos.index_max_snapshots); update DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE (001 through 006) and export DeploymentMode."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE"
      body:
        contains:
          - "006_remote_index_config.sql"
          - "DeploymentMode"
  - operation: modify
    target: CMP-DB-MODELS
    details: "Update FactorySettings (deployment_mode, remote_index_config) and Repo (index_enabled, index_history_depth, index_max_snapshots) SQLModel table models in packages/factory-core/src/factory_core/db/models.py mirroring migrations/006_remote_index_config.sql."
    expect:
      body:
        contains:
          - "006_remote_index_config.sql"
          - "deployment_mode"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Add DeploymentMode and remote index fields to FactorySettingsRecord, RepoRecord, update_factory_settings, register_repo, and update_repo across packages/factory-core/src/factory_core/db/{types,memory_store,postgres_store,repository}.py."
    expect:
      body:
        contains:
          - "DeploymentMode"
          - "remote_index_config"
          - "index_enabled"
  - operation: modify
    target: CNT-FACTORY-INDEX-SERVICE
    details: "Upgrade CNT-FACTORY-INDEX-SERVICE into a DB-free multi-repo snapshot builder/server and warm Harrier ONNX embedding server (providing CTR-FACTORY-INDEX-API) supporting direct GitHub/GitLab push webhooks, PUT /v1/admin/config sync persisted to /snapshots, optional background Git polling, and headless CLI/file config; record DEC-INDEX-SNAPSHOT-PLUS-REMOTE-EMBED, DEC-INDEX-REMOTE-DOC-EMBED-DEFAULT, DEC-INDEX-SPLIT-READ-TOKEN, DEC-INDEX-ISOLATED-EMBED-SUBPROCESS, and DEC-INDEX-DB-FREE-ADMIN-PUSH (with rejected_alternatives)."
    expect:
      frontmatter:
        contracts.provides:
          - "CTR-FACTORY-INDEX-API"
        decisions.id:
          - "DEC-INDEX-SNAPSHOT-PLUS-REMOTE-EMBED"
          - "DEC-INDEX-REMOTE-DOC-EMBED-DEFAULT"
          - "DEC-INDEX-SPLIT-READ-TOKEN"
          - "DEC-INDEX-ISOLATED-EMBED-SUBPROCESS"
          - "DEC-INDEX-DB-FREE-ADMIN-PUSH"
      body:
        contains:
          - "SnapshotStore"
          - "EmbeddingServer"
          - "INDEX_READ_TOKEN"
          - "eidos-ai[semantic]"
          - "/v1/admin/config"
  - operation: add
    target: CMP-INDEX-SNAPSHOT-BUILDER
    details: "Add multi-repo snapshot builder, store, config persistence, and background poller component in apps/index-service/src/index_service/services/snapshots.py managing configurable-depth git mirrors, bounded LRU per-SHA worktree checkouts, eidos index sync --no-semantic (+ eidos index semantic sync --model-dir when embeddings enabled), SQLite online backup export, stdlib compression.zstd / gzip compression, uncompressed + wire SHA-256 manifests, atomic publish keyed by (repo_id, commit_sha, schema_version, embedding_schema_version), retention/LRU eviction, atomic admin_config.json reload, and optional git ls-remote polling."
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
          - "RepoIndexConfig"
  - operation: add
    target: CMP-INDEX-EMBEDDING-SERVER
    details: "Add warm Harrier ONNX embedding server component in apps/index-service/src/index_service/services/embeddings.py managing a single shared persistent stdio JSON-lines worker subprocess launched from /opt/eidos (eidos index embed-worker --model-dir <PATH>, shell=False, _minimal_index_env), keeping apps/index-service/pyproject.toml and uv.lock free of huggingface-hub/tokenizers/onnxruntime (preserving INV-POL-ZERO-LLM-SDKS) with bounded batch/text-length limits, concurrency semaphore, is_query=true|false formatting, and graceful 503 when disabled or weights are unavailable."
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
    details: "Extend ReadOnlyIndexService (apps/index-service/src/index_service/services/service.py) and build_index_http_app (apps/index-service/src/index_service/api/app.py) to route /v1/context and /v1/blast-radius against multi-repo bounded LRU (repo_id, sha) worktree checkouts, enforce split auth (INDEX_READ_TOKEN on read/repos/snapshot/embed, rejected 403 on /rebuild and /v1/admin/config; FACTORY_API_TOKEN on all API routes), expose GET /v1/repos, GET /v1/repos/{repo_id}/index-snapshot, POST /v1/repos/{repo_id}/index-snapshot/rebuild, POST /v1/embed, GET/PUT /v1/admin/config, and direct POST /webhooks/github + POST /webhooks/gitlab push webhook routes reusing ForgeBroker.verify_and_parse_push."
    expect:
      body:
        contains:
          - "CTR-FACTORY-INDEX-API"
          - "INDEX_READ_TOKEN"
          - "/v1/repos/{repo_id}/index-snapshot"
          - "/v1/embed"
          - "/v1/admin/config"
          - "/webhooks/github"
  - operation: add
    target: CTR-FACTORY-INDEX-API
    details: "Define OpenAPI 3.1 contract (0.1.0) in apps/index-service/src/index_service/api/openapi.yaml covering /healthz, GET /v1/repos, POST /v1/context, POST /v1/blast-radius, GET /v1/repos/{repo_id}/index-snapshot, POST /v1/repos/{repo_id}/index-snapshot/rebuild, POST /v1/embed, GET/PUT /v1/admin/config, POST /webhooks/github, and POST /webhooks/gitlab with split INDEX_READ_TOKEN vs FACTORY_API_TOKEN auth."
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
          - "/v1/admin/config"
          - "/webhooks/github"
          - "/webhooks/gitlab"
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
    details: "Add PushEvent model and verify_and_parse_push method to ForgeBroker protocol (ignoring tag refs and all-zero branch-deletion SHAs)."
    expect:
      body:
        contains:
          - "PushEvent"
          - "verify_and_parse_push"
  - operation: modify
    target: CMP-FORGE-BROKER-GITHUB
    details: "Implement verify_and_parse_push on GitHubForgeBroker verifying X-Hub-Signature-256 and parsing GitHub push events (branch refs only, ignoring refs/tags/* and all-zero deletion SHAs, extracting commit SHA, branch, and repository full_name)."
    expect:
      body:
        contains:
          - "verify_and_parse_push"
  - operation: modify
    target: CMP-FORGE-BROKER-GITLAB
    details: "Implement verify_and_parse_push on GitLabForgeBroker verifying X-Gitlab-Token, requiring object_kind == 'push' and X-Gitlab-Event: Push Hook (ignoring refs/tags/* and all-zero deletion SHAs, extracting after/checkout_sha, branch, and project path_with_namespace)."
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
    details: "Extend serve-index (--repo optional, --repos-config, --repo-id, --repo-slug, --repo-clone-url, --default-branch, --forge, --git-token-env, --webhook-secret-env, --snapshot-dir, --enable-embeddings, --model-dir, --history-depth, --max-snapshots, --read-token-env, --max-rebuild-queue, --poll-interval-seconds); extend serve-console-api with --mode full|index-only (skipping Temporal in index-only mode); extend serve-intake with --index-service-url; extend serve-worker with --index-read-token-env and --k8s-index-read-secret; and add build-index-snapshot command."
    expect:
      body:
        contains:
          - "CTR-FACTORY-CLI"
          - "0.15.0"
          - "build_index_snapshot"
          - "--read-token-env"
          - "--index-read-token-env"
          - "--mode"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.15.0 documenting serve-index multi-repo/snapshot/embedding/webhook/polling flags, serve-console-api --mode, serve-intake --index-service-url, serve-worker --index-read-token-env / --k8s-index-read-secret, and build-index-snapshot command."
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
          - "--poll-interval-seconds"
          - "--mode"
          - "--index-service-url"
          - "--index-read-token-env"
          - "--k8s-index-read-secret"
  - operation: modify
    target: CMP-RUNNER-LOCAL-DOCKER
    details: "Support optional pre-run read-only snapshot seeding into the detached clone's eidos/.cache/index.db (uncompressed SHA-256 verified, fail-open fallback), explicitly skip eidos/.cache/ in _sync_sandbox_worktree_to_host_clone, inject EIDOS_FACTORY_URL / read-only EIDOS_FACTORY_INDEX_TOKEN directly in _write_env_file (never via AdapterRequest.extra_env or FACTORY_API_TOKEN), and include EIDOS_FACTORY_INDEX_TOKEN in _redact_secrets_from_log / run_acp_fn redaction."
    expect:
      body:
        contains:
          - "index-snapshot"
          - "EIDOS_FACTORY_URL"
          - "EIDOS_FACTORY_INDEX_TOKEN"
          - "eidos/.cache"
  - operation: modify
    target: CMP-RUNNER-K8S
    details: "Support optional initContainer read-only snapshot pull into /workspace/eidos/.cache/index.db (SHA-256 verified, fail-open), exclude eidos/.cache and eidos/.cache/** from both git ls-files and git diff in main_script, validate index_read_secret_name with _DNS_SUBDOMAIN_RE and 'control' rejection in both K8sRunConfig and build_k8s_job_manifest, inject EIDOS_FACTORY_URL / EIDOS_FACTORY_INDEX_TOKEN via explicit secretKeyRef referencing that dedicated non-control Secret, and add EIDOS_FACTORY_INDEX_TOKEN to request.json secret_env_keys (never envFrom, never control Secrets, never FACTORY_API_TOKEN)."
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
    details: "Wire optional index_service_url into create_intake_app using dynamic PostgreSQL RepoRecord lookup (allowing GitLab Push Hook without requiring non-empty allowed_approvers) and handle verified default-branch GitHub push and GitLab Push Hook events via ForgeBroker.verify_and_parse_push to dispatch idempotent non-blocking POST /v1/repos/{repo_id}/index-snapshot/rebuild requests using FACTORY_API_TOKEN (fail-open on index-service unavailability)."
    expect:
      body:
        contains:
          - "index-snapshot/rebuild"
          - "verify_and_parse_push"
          - "Push Hook"
  - operation: modify
    target: CTR-FACTORY-INTAKE-API
    details: "Bump CTR-FACTORY-INTAKE-API to 0.6.0 documenting default-branch GitHub push and GitLab Push Hook webhook triggering of idempotent index snapshot rebuilds (declaring X-Gitlab-Event in apps/intake/src/intake/api/openapi.yaml)."
    expect:
      frontmatter:
        version: "0.6.0"
      body:
        contains:
          - "push"
          - "Push Hook"
          - "index-snapshot/rebuild"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-API
    details: "Support Temporal-optional Remote Index Only mode (IndexOnlyConsoleController), IndexAdminClient / HttpIndexAdminClient syncing PostgreSQL repo and remote_index_config changes to DB-free index-service via PUT /v1/admin/config, and /v1/remote-index/* status/settings/sync/rebuild routes."
    expect:
      body:
        contains:
          - "IndexOnlyConsoleController"
          - "HttpIndexAdminClient"
          - "/v1/remote-index"
  - operation: modify
    target: CMP-CONSOLE-API-APP
    details: "Add IndexOnlyConsoleController, IndexAdminClient, and HttpIndexAdminClient in apps/console-api/src/console_api/services/clients.py; extend create_console_api_app and config_routes.py with deployment_mode='index_only' setup flow (no provider/model required), per-repo index settings + automatic PUT /v1/admin/config sync to index-service, GET /v1/remote-index, PUT /v1/remote-index/settings, POST /v1/remote-index/sync, POST /v1/remote-index/repos/{repo_id}/rebuild, audited mutations, and remote_index_updated SSE notifications."
    expect:
      body:
        contains:
          - "IndexOnlyConsoleController"
          - "HttpIndexAdminClient"
          - "/v1/remote-index"
          - "index_only"
  - operation: modify
    target: CTR-FACTORY-CONSOLE-API
    details: "Bump CTR-FACTORY-CONSOLE-API to 0.4.0 documenting GET /v1/remote-index, PUT /v1/remote-index/settings, POST /v1/remote-index/sync, POST /v1/remote-index/repos/{repo_id}/rebuild, deployment_mode in /v1/setup/* and /v1/settings, and per-repo index fields in /v1/repos*."
    expect:
      frontmatter:
        version: "0.4.0"
      body:
        contains:
          - "/v1/remote-index"
          - "/v1/remote-index/settings"
          - "/v1/remote-index/sync"
          - "/v1/remote-index/repos/{repo_id}/rebuild"
          - "deployment_mode"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-WEB
    details: "Add /index route (SCR-REMOTE-INDEX) for multi-repo Remote Index management, live snapshot status, Rebuild Now, global/per-repo index settings, and copyable developer eidos CLI snippets; update /setup (SCR-SETUP-WIZARD) with Remote Index Only vs Full Software Factory mode selector; adapt navigation for index_only mode; add remote_index_updated to SSE_MUTATION_EVENTS."
    expect:
      body:
        contains:
          - "SCR-REMOTE-INDEX"
          - "/index"
          - "remote_index_updated"
  - operation: modify
    target: CLT-FACTORY-CONSOLE
    details: "Bump CLT-FACTORY-CONSOLE to 0.3.0 registering SCR-REMOTE-INDEX in screens."
    expect:
      frontmatter:
        version: "0.3.0"
        screens:
          - "SCR-REMOTE-INDEX"
  - operation: modify
    target: SCR-SETUP-WIZARD
    details: "Update SCR-SETUP-WIZARD (/setup) to select deployment_mode ('Remote Index Only' vs 'Full Software Factory'), skipping LLM provider/model fields when index_only is chosen and redirecting to /index."
    expect:
      body:
        contains:
          - "index_only"
          - "Remote Index Only"
  - operation: add
    target: SCR-REMOTE-INDEX
    details: "Add Operator Console screen spec at eidos/design/clients/factory-console/screens/remote-index.md (route /index, version 0.1.0) covering multi-repo index management, global/per-repo settings, live snapshot table, Rebuild Now, and copyable developer eidos CLI config snippets."
    expect:
      frontmatter:
        version: "0.1.0"
        route: "/index"
      body:
        contains:
          - "Rebuild Now"
          - "eidos index pull"
          - "INDEX_READ_TOKEN"
  - operation: modify
    target: CAP-OPERATOR-CONSOLE
    details: "Bump CAP-OPERATOR-CONSOLE to 0.4.0 adding SCR-REMOTE-INDEX and binding INV-CONSOLE-REMOTE-INDEX-MODE-AND-SYNC."
    expect:
      frontmatter:
        version: "0.4.0"
        experience.screens:
          - "SCR-REMOTE-INDEX"
        technical.invariants.id:
          - "INV-CONSOLE-REMOTE-INDEX-MODE-AND-SYNC"
  - operation: add
    target: INV-CONSOLE-REMOTE-INDEX-MODE-AND-SYNC
    details: "Bind UI-configured Remote Index Only mode (zero Temporal/provider/model required on setup), DB-free index-service PUT /v1/admin/config sync (env-var refs only, rejecting INDEX_READ_TOKEN 403), /v1/remote-index/* audit logging, and Console /index + /setup mode routing."
    expect:
      frontmatter:
        rule: "index_only"
        test_binding: "apps/console-api/tests/test_remote_index_api.py::test_remote_index_only_mode_setup_sync_and_rebuild"
  - operation: modify
    target: CAP-HOSTED-FACTORY-RUNTIME
    details: "Bump CAP-HOSTED-FACTORY-RUNTIME to 0.5.0 registering CMP-INDEX-SNAPSHOT-BUILDER, CMP-INDEX-EMBEDDING-SERVER, CTR-FACTORY-INDEX-API, and the five new index snapshot/embedding/push/isolation invariants."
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
    details: "Bind immutable multi-repo snapshot backup export, (repo_id, commit_sha, schema_version, embedding_schema_version) keying, uncompressed + wire SHA-256 verification, retention eviction, direct GitHub/GitLab push webhook trigger on index-service, and admin_config.json restart persistence."
    expect:
      frontmatter:
        rule: "SHA-256"
        test_binding: "apps/index-service/tests/test_index_snapshots.py::test_snapshot_backup_digest_keying_and_retention"
  - operation: add
    target: INV-INDEX-SNAPSHOT-NO-WORKER-WRITEBACK
    details: "Bind read-only snapshot serving and split-token invariant rejecting upload/PUT/PATCH/DELETE snapshot mutations, unsafe repo_id/sha traversal, INDEX_READ_TOKEN on /rebuild and /v1/admin/config (403), and unauthenticated access (401)."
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
    details: "Bind Kubernetes NetworkPolicy and manifest isolation allowing worker-sandbox egress to index-service TCP 8081 only (never 5432/7233/8080/8082), dedicated non-control index_read_secret_name Secret, single RWO PVC index-service-data (subPath snapshots + models, replicas=1, limits.memory=2Gi), standalone index-only Compose + K8s overlay excluding Temporal/worker/intake, and eidos/.cache exclusion from both LocalDockerRunner and KubernetesSandboxRunner patch extraction."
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
# SpecDelta: Centralize Repo Index Snapshots, Remote Harrier Embeddings, and Standalone Remote Index Mode

## Problem Statement
Today `apps/index-service` runs read-only `eidos context` and `eidos index blast-radius` queries against a single static `--repo /repo` checkout cloned with `--depth 1` (`replicas: 2`, independent `emptyDir` mounts, no refresh on push, no multi-repo support, no `repo_id`/`commit_sha` keying, no snapshot or embedding API). Meanwhile, teams who want to run centralized Eidos remote index snapshots + warm Harrier ONNX embeddings across multiple repositories without running Temporal, coding-agent workers, or LLM API keys have no standalone UI-configured deployment mode.

## Decisions Summary (Recorded on `CNT-FACTORY-INDEX-SERVICE` upon Apply)
To avoid `DUPLICATE_DECISION` during `eidos delta verify`, formal `decisions:` entries (including `rejected_alternatives`) live exclusively on `CNT-FACTORY-INDEX-SERVICE` when implemented:
- **`DEC-INDEX-SNAPSHOT-PLUS-REMOTE-EMBED`**: Immutable base `index.db` snapshots built once per `(repo_id, commit_sha, schema_version, embedding_schema_version)` plus warm `POST /v1/embed`. Developers and workers pull read-only copies locally (`eidos index pull` + cold auto-seed) with offline BM25 fallback.
- **`DEC-INDEX-REMOTE-DOC-EMBED-DEFAULT`**: `POST /v1/embed` accepts `is_query: true|false` under strict batch/byte caps; upstream `eidos` defaults to query-only remote embeddings (`remote_embed_docs: false`) with opt-in bounded inline doc refresh (`remote_embed_docs: true`, capped at `max_inline_refresh`).
- **`DEC-INDEX-SPLIT-READ-TOKEN`**: Split a dedicated read-only `INDEX_READ_TOKEN` (stored in non-control Secret `eidos-factory-index-read-secrets`, never `FACTORY_API_TOKEN`) from `FACTORY_API_TOKEN`. `INDEX_READ_TOKEN` grants `GET /v1/repos`, `GET /v1/repos/{repo_id}/index-snapshot`, `POST /v1/embed`, `POST /v1/context`, and `POST /v1/blast-radius`, and is rejected with HTTP `403` on `/rebuild` and `/v1/admin/config`.
- **`DEC-INDEX-ISOLATED-EMBED-SUBPROCESS`**: Install `"eidos-ai[semantic]==1.2.0"` solely in `/opt/eidos` inside `apps/index-service/Dockerfile` and drive one shared persistent stdio JSON-lines worker (`eidos index embed-worker --model-dir <PATH>`, `shell=False`, `_minimal_index_env`) across all repositories, keeping `apps/index-service/pyproject.toml` and `uv.lock` completely free of ML SDK dependencies (`INV-POL-ZERO-LLM-SDKS`).
- **`DEC-INDEX-DB-FREE-ADMIN-PUSH`**: Keep `index-service` 100% PostgreSQL-free (zero `DATABASE_URL`, port `5432` blocked in K8s `NetworkPolicy`). In UI-configured deployments (both **Remote Index Only** and **Full Factory**), `console-api` stores multi-repo and remote-index settings in PostgreSQL 18 (migration `0006`) and pushes sanitized config (env-var references only, zero raw secrets) to `index-service` via `PUT /v1/admin/config` (`FACTORY_API_TOKEN` only), which `index-service` persists atomically to `<snapshot_dir>/admin_config.json` for restart recovery. Headless `--repos-config` / single-repo flags also work without PostgreSQL or UI.

## Proposed Specification Changes
1. **Migration `0006` (`CNT-FACTORY-DB`, `CMP-DB-MODELS`, `CMP-DB-REPOSITORY`)**:
   - `migrations/006_remote_index_config.sql` + Alembic `0006_remote_index_config.py` (head after `0005`): add `factory_settings.deployment_mode` (`'full' | 'index_only'`), `factory_settings.remote_index_config JSONB`, and `repos.{index_enabled, index_history_depth, index_max_snapshots}`.
2. **DB-Free Multi-Repo `index-service` (`CNT-FACTORY-INDEX-SERVICE`, `CMP-INDEX-SNAPSHOT-BUILDER`, `CMP-INDEX-EMBEDDING-SERVER`, `CMP-INDEX-SERVICE-CLIENT`, `CTR-FACTORY-INDEX-API` `0.1.0`)**:
   - Multi-repo bare/mirror checkouts with configurable `history_depth` (default `500`), bounded LRU per-SHA `git worktree` checkouts, `eidos index sync --no-semantic` (+ `eidos index semantic sync --model-dir <PATH>` when enabled), SQLite online `backup()`, `compression.zstd` / `gzip`, uncompressed + wire SHA-256 digests, atomic publish, retention/LRU eviction, atomic `admin_config.json` reload, and optional background `git ls-remote` polling (`--poll-interval-seconds`).
   - Single warm shared `eidos index embed-worker --model-dir <PATH>` subprocess serving `POST /v1/embed` (`is_query`, `max_batch_size=16`, `max_text_chars=16384`, `max_body_bytes=256 KiB`, `503` when disabled/missing weights).
   - Direct push webhook routes `POST /webhooks/github` and `POST /webhooks/gitlab` reusing `ForgeBroker.verify_and_parse_push` (per-repo `webhook_secret_env` env refs, default-branch filtering, idempotent rebuild queueing).
   - Split auth: `INDEX_READ_TOKEN` allowed on `GET /v1/repos`, `GET /v1/repos/{repo_id}/index-snapshot`, `POST /v1/embed`, `POST /v1/context`, `POST /v1/blast-radius` and rejected `403` on `/rebuild` and `/v1/admin/config`; zero upload/writeback snapshot routes.
3. **ForgeBroker & Intake Push Trigger (`CNT-FACTORY-FORGE-BROKER`, `CMP-FORGE-BROKER-*`, `CMP-INTAKE-HTTP-APP`, `CTR-FACTORY-INTAKE-API` `0.6.0`)**:
   - Add `PushEvent` and `verify_and_parse_push` across GitHub (`X-Hub-Signature-256`, `push`) and GitLab (`X-Gitlab-Token`, `X-Gitlab-Event: Push Hook`, `object_kind == 'push'`), ignoring `refs/tags/*` and all-zero deletion SHAs.
   - Wire fail-open default-branch push rebuild dispatch from `apps/intake` (`serve-intake --index-service-url`) to `index-service` using `FACTORY_API_TOKEN`.
4. **Console API & Console Web UI-Configured Remote Index Mode (`CNT-FACTORY-CONSOLE-API`, `CMP-CONSOLE-API-APP`, `CTR-FACTORY-CONSOLE-API` `0.4.0`, `CNT-FACTORY-CONSOLE-WEB`, `CLT-FACTORY-CONSOLE` `0.3.0`, `SCR-SETUP-WIZARD`, `SCR-REMOTE-INDEX`, `CAP-OPERATOR-CONSOLE` `0.4.0`)**:
   - `serve-console-api --mode full|index-only`: in `index-only`, boots without connecting to Temporal using `IndexOnlyConsoleController` (returning `503` on ticket/wave workflow mutations).
   - `HttpIndexAdminClient` pushes sanitized repo/index config to `index-service` via `PUT /v1/admin/config` on startup, setup completion, repo CRUD, and `/v1/remote-index/*` endpoints.
   - `/setup` lets operators choose **Remote Index Only** (skipping LLM provider/API-key/model, redirecting to `/index`) or **Full Software Factory**.
   - `/index` (`SCR-REMOTE-INDEX`) manages multiple repos, global/per-repo index settings, live snapshot status/SHAs, one-click **"Rebuild Now"**, **"Sync Now"**, and copyable developer `eidos/eidos.yaml` + `eidos index pull` snippets.
5. **Runners, Standalone Deploy Manifests & Docs (`CMP-RUNNER-LOCAL-DOCKER`, `CMP-RUNNER-K8S`, `CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI` `0.15.0`)**:
   - `LocalDockerRunner` & `KubernetesSandboxRunner`: optional read-only snapshot seeding, `eidos/.cache` exclusion from patch extraction, `EIDOS_FACTORY_URL`/`EIDOS_FACTORY_INDEX_TOKEN` injection & log redaction (dedicated non-control `index_read_secret_name` Secret on K8s).
   - Kubernetes `deploy/k8s/base/index-service.yaml`: `replicas: 1` (`Recreate`), single `ReadWriteOnce` PVC `index-service-data` (`10Gi`, `subPath: snapshots` and `subPath: models`), `limits.memory: 2Gi`, `sizeLimit` on `emptyDir` mounts, split `eidos-factory-index-read-secrets` Secret; `networkpolicy.yaml` adds `worker-sandbox -> index-service:8081` only.
   - Standalone manifests: `deploy/compose/docker-compose.index.yml` + `.env.index.example` (`postgres`, `migrate`, `index-service`, `console-api --mode index-only`, `console` — zero Temporal/intake/worker/LLM keys), `deploy/k8s/overlays/index-only/`, and `docs/src/how-to/deploy-index-standalone.md`.

## Cross-Repo Companion PR (`mchawa/eidos`)
Implemented in parallel via companion SpecDelta `DLT-2026-244-SUPPORT-REMOTE-E18E` on `mchawa/eidos` (`feat/remote-index-snapshots-and-embed`). Dockerfiles retain the released PyPI pin `eidos-ai==1.2.0` (`"eidos-ai[semantic]==1.2.0"` in `apps/index-service/Dockerfile`) until the companion `mchawa/eidos` PR merges and releases, keeping `compose-smoke` CI green immediately.

## Security & Trust Boundary
- **Split Read vs Control Token (`DEC-INDEX-SPLIT-READ-TOKEN`)**: `FACTORY_API_TOKEN` is never given to developer laptops or worker sandboxes. Read-only `INDEX_READ_TOKEN` lives in a dedicated non-control Secret, gets `403` on `/rebuild` and `/v1/admin/config`, and cannot authenticate `intake:8080` or `console-api:8082`.
- **DB-Free Index Service**: `index-service` never receives `DATABASE_URL` and remains blocked from PostgreSQL `5432` in K8s `NetworkPolicy`.
- **Zero Worker Writeback & Zero Raw Secrets**: Snapshots are strictly read-only (`GET`); `admin_config.json` and PostgreSQL store env-var names only (never raw Git tokens or webhook secrets).
- **Zero LLM SDKs (`POL-ZERO-LLM-SDKS`)** and **Zero Cross-Service Imports (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`)**.

## Sequencing & Dependencies
- **Apply `DLT-2026-014` first** (before `DLT-2026-016` and `DLT-2026-017`): migration `0006`, `CTR-FACTORY-CLI` `0.15.0`, `CTR-FACTORY-INTAKE-API` `0.6.0`, `CTR-FACTORY-CONSOLE-API` `0.4.0`, `CLT-FACTORY-CONSOLE` `0.3.0`, `CAP-OPERATOR-CONSOLE` `0.4.0`, `CAP-HOSTED-FACTORY-RUNTIME` `0.5.0`, `CTR-FACTORY-INDEX-API` `0.1.0`.
- `DLT-2026-016` chains after `DLT-2026-014` (`CTR-FACTORY-CONSOLE-API` `0.5.0`, `CLT-FACTORY-CONSOLE` `0.4.0`, `CAP-OPERATOR-CONSOLE` `0.5.0`), and `DLT-2026-017` chains after both (migration `0007_scheduled_jobs.sql`, `CTR-FACTORY-CONSOLE-API` `0.6.0`, `CLT-FACTORY-CONSOLE` `0.5.0`, `CAP-OPERATOR-CONSOLE` `0.6.0`).

## Non-Goals
- No live remote SQLite/PostgreSQL replacement for local `eidos/.cache/index.db`.
- No snapshot upload/writeback from developer laptops or worker sandboxes into `eidos-factory`.
- No OIDC/SSO per-developer token issuance in this delta (layered by `DLT-2026-016`).
- No LLM gateway proxy (`DEC-SYS-NO-AI-GATEWAY`) or ML SDK packages in `eidos-factory` workspace `pyproject.toml`/`uv.lock` (`POL-ZERO-LLM-SDKS`).

## Implementation Plan
1. **Migration `0006` & DB Layer (`CNT-FACTORY-DB`, `CMP-DB-MODELS`, `CMP-DB-REPOSITORY`)**: Author `migrations/006_remote_index_config.sql`, `alembic/versions/0006_remote_index_config.py` (covered via parent `CNT-FACTORY-DB`), update `models.py`, `types.py`, `memory_store.py`, `postgres_store.py`, `__init__.py`, and `packages/factory-core/tests/test_migrations.py`.
2. **ForgeBroker Push Parsing (`CNT-FACTORY-FORGE-BROKER`, `CMP-FORGE-BROKER-{PROTOCOL,GITHUB,GITLAB}`)**: Add `PushEvent` and `verify_and_parse_push` across `forge_broker/{base,github,gitlab,__init__}.py`.
3. **DB-Free Multi-Repo `index-service` (`CNT-FACTORY-INDEX-SERVICE`, `CMP-INDEX-SNAPSHOT-BUILDER`, `CMP-INDEX-EMBEDDING-SERVER`, `CMP-INDEX-SERVICE-CLIENT`, `CTR-FACTORY-INDEX-API`)**: Implement `services/snapshots.py`, `services/embeddings.py`, update `services/service.py`, `api/app.py`, `__init__.py` (covered via parent `CNT-FACTORY-INDEX-SERVICE`), author `api/openapi.yaml` (`0.1.0`), and update `apps/index-service/Dockerfile` (`"eidos-ai[semantic]==1.2.0"` in `/opt/eidos`, covered via parent `CNT-FACTORY-INDEX-SERVICE`).
4. **Intake Push Trigger (`CMP-INTAKE-HTTP-APP`, `CTR-FACTORY-INTAKE-API`)**: Wire optional `index_service_url` into `apps/intake/src/intake/api/app.py` (allowing GitLab `Push Hook` without `allowed_approvers`) and update `apps/intake/src/intake/api/openapi.yaml` (`0.6.0`; `CNT-FACTORY-INTAKE` covered via `CMP-INTAKE-HTTP-APP` and `CTR-FACTORY-INTAKE-API`).
5. **CLI & Sandbox Runners (`CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI`, `CMP-RUNNER-LOCAL-DOCKER`, `CMP-RUNNER-K8S`)**: Update `cli.py` (`serve-index`, `serve-console-api --mode`, `serve-intake --index-service-url`, `serve-worker --index-read-token-env/--k8s-index-read-secret`, `build-index-snapshot`), `docker_runner.py`, `k8s_runner.py` (`CNT-FACTORY-RUNNER` covered via both components), and `apps/worker/src/worker/services/sandboxes.py` (body-only; no spec mutation).
6. **Console API & Console Web (`CNT-FACTORY-CONSOLE-API`, `CMP-CONSOLE-API-APP`, `CTR-FACTORY-CONSOLE-API`, `CNT-FACTORY-CONSOLE-WEB`, `CLT-FACTORY-CONSOLE`, `SCR-SETUP-WIZARD`, `SCR-REMOTE-INDEX`)**: Implement `IndexOnlyConsoleController`, `IndexAdminClient`/`HttpIndexAdminClient`, `/v1/remote-index/*` routes, `deployment_mode` setup & settings, and automatic `PUT /v1/admin/config` sync in `console_api`; implement `/index` (`apps/console/app/routes/remote-index.tsx`), `/setup` mode selector, `console-layout.tsx`, `routes.ts`, `api.server.ts`, `types.ts`.
7. **Deployment Manifests, Docs, Specs & Verification (`SYS-EIDOS-FACTORY`, `CAP-HOSTED-FACTORY-RUNTIME`, `CAP-OPERATOR-CONSOLE`, `INV-*`)**:
   - Update `deploy/k8s/base/{index-service,worker,intake,configmap,secret.example,worker-sandbox-template,networkpolicy}.yaml`, `deploy/compose/docker-compose.yml` + `.env.example`; add `deploy/compose/docker-compose.index.yml` + `.env.index.example`, `deploy/k8s/overlays/index-only/`, and `docs/src/how-to/deploy-index-standalone.md` (wired in `docs/zensical.toml`).
   - Update all targeted living specs and bind all 6 new `INV-*` invariants; run live cross-repo E2E verification against `mchawa/eidos`, full test/coverage/lint/type/console/docs gates, `eidos delta verify DLT-2026-014`, fresh adversarial diff review, `eidos delta apply DLT-2026-014`, and final `eidos drift --uncommitted --strict --fail-on-warnings --json`.
