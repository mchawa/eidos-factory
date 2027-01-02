# Design Decisions

This page summarizes the key architectural decisions recorded in [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md), [`ARCH-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/system-architecture.md), and owning container specifications under `eidos/architecture/containers/`.

## 1. Four Focused Stateless Services (`DEC-SYS-MONOREPO-FOUR-SERVICES`, `DEC-ARCH-STATELESS-SERVICES-NO-CROSS-IMPORTS`)

Splitting HTTP API serving (`api-index`), warm embedding serving (`svc-embed` — default local Harrier ONNX pool or optional zero-SDK OpenAI-compatible HTTP upstream via `DEC-SVC-EMBED-OPENAI-COMPAT-BACKEND`), background Git/Eidos indexing (`worker-indexer`), and SSR UI rendering (`web-console`) eliminates single-replica RWO PVC locks, keeps developer snapshot downloads isolated from CPU-heavy Git rebuilds, and enforces clean security boundaries (for example, `api-index` has zero `git` or `eidos` binaries and `svc-embed` has zero database access).

## 2. PostgreSQL 18 `FOR UPDATE SKIP LOCKED` Queue & Per-Service Migrations (`DEC-SYS-PG-QUEUE-PLUS-S3-STORE`, `DEC-DB-TABLE-FREE-CORE-AND-PER-SERVICE-ALEMBIC`, `DEC-ARCH-INCREMENTAL-SNAPSHOT-PIPELINE`)

Using PostgreSQL 18 directly as the durable job queue — reinforced by per-branch `uq_index_jobs_repo_branch_queued`, per-repo `uq_index_jobs_repo_running`, per-repo transaction and prune advisory locks, and fenced `(id, worker_id, attempts)` leases — provides exact at-most-one-build-per-repo semantics, per-branch commit coalescing, crash recovery, and leader-elected polling with zero extra workflow broker infrastructure. Each stateful service owns its own Alembic directory (`apps/api-index/alembic/` with `alembic_version_api_index` owning 7 tables and `apps/worker-indexer/alembic/` with `alembic_version_worker_indexer` owning 3 tables — 10 tables total) with zero cross-service foreign keys so migrations evolve independently and run in any order (`api-index` never reads `repo_poll_state.branch_heads`, preserving zero-downtime rolling upgrades).

## 3. RustFS / S3 via Pure Async `httpx` SigV4 & Immutable Prefixes (`DEC-STORAGE-HTTPX-SIGV4-PATH-STYLE`, `DEC-STORAGE-IMMUTABLE-PORTAL-PREFIXES`, `DEC-INDEXER-GRACE-AGED-S3-DELETION`)

Storing immutable `.zst`/`.gz` snapshots (`snapshots/{slug_part}--{id}/...`) and content-addressed static portal bundles (`portals/{slug_part}--{id}/{commit_sha}-{build_id}`) in S3-compatible object storage (bundled Apache-2.0 RustFS by default, or AWS S3 / GCS / Cloudflare R2 via `overlays/external-s3` or Helm `externalS3.enabled=true`) keeps PostgreSQL WAL lean and enables stateless multi-replica services plus optional `302` presigned download offload. Implementing AWS SigV4 directly over async `httpx` avoids pulling heavy `boto3`/`aiobotocore` dependency trees into the workspace, while deferring S3 object deletion to the dedicated-lock (`ORPHAN_GC_LEADER_LOCK_KEY`) grace-aged `OrphanGarbageCollector` eliminates 0-second races against active `302` presigned redirects and signed portal tickets.

## 4. DB-Managed Repo-Scoped SHA-256 Tokens & Private Caching (`INV-AUTH-TOKEN-SCOPED-AND-HASHED`, `DEC-API-INDEX-PRIVATE-SNAPSHOT-CACHING`)

Organizations indexing 100+ repositories need least-privilege credentials scoped to individual teams or repositories plus instant revocation without pod restarts. Storing only SHA-256 hashes in `api_tokens` + `api_token_repos` (paired with bootstrap `ADMIN_API_TOKEN`) delivers zero-external-IdP operation out of the box, while authenticated pinned-SHA snapshot responses emit `Cache-Control: private, max-age=31536000, immutable` with `Vary: Authorization` so shared proxies never leak snapshots across principals.

## 5. Direct Web Console to `api-index`, Custom `server.mjs` & Client-Side Queries (`DEC-SYS-DIRECT-WEB-CONSOLE-ADMIN-API`, `DEC-CLT-DIRECT-ADMIN-API-BFF`, `DEC-WEB-CONSOLE-CUSTOM-SERVER-PORTAL-REDACTION`)

Connecting `web-console` directly to `api-index` `/v1/admin/*` eliminates redundant BFF hops and duplicate CRUD/audit logic, while serving the SSR bundle through `apps/web-console/server.mjs` redacts signed `/portal/<ticket>` paths from access logs and emits global security/`no-store` headers. Similarly, dropping remote server-side context and blast-radius execution keeps `api-index` completely free of Git worktrees and `eidos` binaries while developer machines query pulled local `index.db` snapshots at native SQLite speed.

## 6. Per-Branch Snapshot Tracking with ReDoS-Safe Glob Matching & Shared Object Keys

Repositories configure `tracked_branches` (exact branch names and case-sensitive globs `*`, `?`, `**`, evaluated via an `O(|B| * |P|)` NFA matcher) while keeping `snapshots` scoped per `(repo_id, branch)`. Branches sharing a commit SHA share immutable content-addressed S3 keys safely across retention pruning (`repo_lock` + cross-branch `keep_keys` protection), and `MirrorCache` serializes fetches per repository with a per-`repo_id` lock and unique per-job scratch refs (`refs/eidos/job-{job_id}`, cleaned up in `finally`) to prevent both Git directory/file ref conflicts and intra-pod concurrent job races.
