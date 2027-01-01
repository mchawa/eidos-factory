# Design Decisions

This page summarizes the key architectural decisions recorded in [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md) and [`ARCH-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/system-architecture.md).

## 1. Four Focused Stateless Services (`DEC-DLT-FOUR-STATELESS-SERVICES`)

Splitting HTTP API serving (`api-index`), warm Harrier ONNX inference (`svc-embed`), background Git/Eidos indexing (`worker-indexer`), and SSR UI rendering (`web-console`) eliminates single-replica RWO PVC locks, keeps developer snapshot downloads isolated from CPU-heavy Git rebuilds, and enforces clean security boundaries (for example, `api-index` has zero `git` or `eidos` binaries and `svc-embed` has zero database access).

## 2. PostgreSQL 18 `FOR UPDATE SKIP LOCKED` Queue & Per-Service Migrations (`DEC-DLT-PG-SKIP-LOCKED-QUEUE`)

Using PostgreSQL 18 directly as the durable job queue — reinforced by per-branch `uq_index_jobs_repo_branch_queued`, per-repo `uq_index_jobs_repo_running`, per-repo transaction and prune advisory locks, and fenced `(id, worker_id, attempts)` leases — provides exact at-most-one-build-per-repo semantics, per-branch commit coalescing, crash recovery, and leader-elected polling with zero extra workflow broker infrastructure. Each stateful service owns its own Alembic directory (`apps/api-index/alembic/` with `alembic_version_api_index` and `apps/worker-indexer/alembic/` with `alembic_version_worker_indexer`) with zero cross-service foreign keys so migrations evolve independently and run in any order (`api-index` never reads `repo_poll_state.branch_heads`, preserving zero-downtime rolling upgrades).

## 3. RustFS / S3 via Pure Async `httpx` SigV4 (`DEC-DLT-RUSTFS-SIGV4-SNAPSHOTS`)

Storing immutable `.zst` and `.gz` snapshots in S3-compatible object storage (bundled Apache-2.0 RustFS by default, or AWS S3 / GCS / Cloudflare R2 via `overlays/external-s3`) keeps PostgreSQL WAL lean and enables stateless multi-replica services plus optional `302` presigned download offload. Implementing AWS SigV4 directly over async `httpx` avoids pulling heavy `boto3`/`aiobotocore` dependency trees into the workspace.

## 4. DB-Managed Repo-Scoped SHA-256 Tokens (`DEC-DLT-DB-SCOPED-SHA256-TOKENS`)

Organizations indexing 100+ repositories need least-privilege credentials scoped to individual teams or repositories plus instant revocation without pod restarts. Storing only SHA-256 hashes in `api_tokens` + `api_token_repos` (paired with bootstrap `ADMIN_API_TOKEN`) delivers zero-external-IdP operation out of the box.

## 5. Direct Web Console to `api-index` & Client-Side Queries (`DEC-DLT-DIRECT-WEB-CONSOLE-API`)

Connecting `web-console` directly to `api-index` `/v1/admin/*` eliminates redundant BFF hops and duplicate CRUD/audit logic. Similarly, dropping remote server-side context and blast-radius execution keeps `api-index` completely free of Git worktrees and `eidos` binaries while developer machines query pulled local `index.db` snapshots at native SQLite speed.

## 6. Per-Branch Snapshot Tracking with ReDoS-Safe Glob Matching & Shared Object Keys

Repositories configure `tracked_branches` (exact branch names and case-sensitive globs `*`, `?`, `**`, evaluated via an `O(|B| * |P|)` NFA matcher) while keeping `snapshots` scoped per `(repo_id, branch)`. Branches sharing a commit SHA share immutable content-addressed S3 keys safely across retention pruning (`repo_lock` + cross-branch `keep_keys` protection), and `MirrorCache` fetches every branch into a single flat scratch ref (`refs/eidos/target`) to prevent Git directory/file ref conflicts.
