---
type: tech/component
id: CMP-INDEXER-PIPELINE
title: "Incremental Snapshot Builder, Mirror Cache & Orphan GC"
container: CNT-WORKER-INDEXER
status: active
source_path:
  - "apps/worker-indexer/src/worker_indexer/services/builder.py"
  - "apps/worker-indexer/src/worker_indexer/services/mirror_cache.py"
domain: DOM-REMOTE-INDEXING
---
# Component: Incremental Snapshot Builder, Mirror Cache & Orphan GC

## Responsibility
Implements the end-to-end incremental snapshot build pipeline (`IncrementalSnapshotBuilder`), bounded-disk LRU bare Git mirror cache (`MirrorCache`), and leader-locked grace-aged orphan object garbage collector (`OrphanGarbageCollector`).

Maintains shallow bare mirrors under `{INDEXER_WORK_DIR}/mirrors/` with hardened Git flags (`HARDENED_GIT_FLAGS`, plus `protocol.file.allow=never` on remote fetches) and ephemeral `0o700` `GIT_ASKPASS` gated by `validate_secret_env_ref` + `ALLOWED_SECRET_ENVS`. Checks out ephemeral detached worktrees, seeds prior `.zst` snapshots fail-open from `SnapshotStore` (explicitly catching `compression.zstd.ZstdError`), runs offline-safe `eidos index sync --no-semantic --json` (`HF_HUB_OFFLINE=1`, `EIDOS_NO_UPDATE_CHECK=1`), fail-open remote `eidos index semantic sync --json` against `svc-embed`, and optional fail-open `eidos portal build -p eidos -o <export>/portal --no-single-file` (rejecting symlinked `eidos/` before spawning the subprocess and recording `portal_warning` on CLI/timeout/symlink/traversal/upload failure), exports SQLite via `export_clean_sqlite_backup` (`sqlite3.Connection.backup()`), compresses `.zst` and `.gz` with SHA-256 digests, and uploads immutable content-addressed snapshot keys plus validated static portal assets (non-HTML assets concurrently bounded by `PORTAL_TRANSFER_CONCURRENCY = 16`, `index.html` strictly last) to `SnapshotStore`. `OrphanGarbageCollector` sweeps aged unreferenced objects under both `snapshots/` and `portals/` using `O(1)` 3-segment portal prefix lookup and bounded concurrent deletions.

## Public Surface
- `IncrementalSnapshotBuilder`
- `BuildArtifacts`
- `PublishedSnapshotResult`
- `SeedOutcome`
- `SnapshotBuildError`
- `LeaseLostError`
- `PORTAL_TRANSFER_CONCURRENCY`
- `export_clean_sqlite_backup`
- `OrphanGarbageCollector`
- `OrphanGCResult`
- `MirrorCache`
- `MirrorCacheError`
- `IndexerError`
- `CheckedOutWorktree`
- `HARDENED_GIT_FLAGS`
- `minimal_subprocess_env`
- `resolve_repo_clone_source`
- `validate_commit_sha`
