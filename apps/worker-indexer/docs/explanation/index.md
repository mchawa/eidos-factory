# `worker-indexer` Explanation

## Stateless horizontal scaling without ONNX weights

`worker-indexer` bundles only `git` and plain `eidos-ai==1.4.0` inside `/opt/eidos`—zero ONNX runtime libraries or Harrier model weights live in the worker image. When `server_settings.enable_embeddings` is enabled and `EMBED_SERVICE_URL` is configured, semantic synchronization delegates vector inference over internal HTTP to `svc-embed` (`POST /v1/embed`) and always fails open to `embedding_warning` so AST and BM25 snapshots remain available even if embeddings are unavailable.

## Incremental seeding and clean SQLite exports

Before running `eidos index sync --no-semantic --json`, the builder rejects symlinks/escapes on `eidos`, `eidos/.cache`, and `index.db{,-wal,-shm,-journal}` and purges repo-committed SQLite sidecars, then downloads the target branch's latest `zstd` snapshot (falling back to `default_branch`'s latest snapshot for brand-new branches) from `SnapshotStore` and stream-decompresses it into `<worktree>/eidos/.cache/index.db` via `O_NOFOLLOW | O_EXCL` + `os.replace`. Because Python 3.14's `compression.zstd.ZstdError` subclasses `Exception` directly rather than `OSError` or `ValueError`, the seeder catches `zstd.ZstdError` explicitly alongside SQLite header verification and `PRAGMA quick_check`, failing open to a clean cold build whenever a prior artifact is missing or corrupt.

After synchronization completes, the builder exports a standalone SQLite database using online `sqlite3.Connection.backup()` with worktree containment checks, `PRAGMA journal_mode = DELETE`, and `PRAGMA quick_check`, computes uncompressed and wire SHA-256 digests while streaming `.zst` and deterministic `.gz` files, and addresses objects by immutable content-addressed keys (`snapshots/{slug_part}--{repo_id}/{commit_sha}/{schema}_{emb}/{sha256[:16]}/index.db.{zst|gz}` and immutable portal prefixes `portals/{slug_part}--{repo_id}/{commit_sha}-{build_id}`).

## Fenced leases, grace-aged pruning, and dedicated-lock orphan GC

Multiple `worker-indexer` replicas claim jobs via PostgreSQL `FOR UPDATE SKIP LOCKED` with per-repo mutual exclusion. Each active job runs a background heartbeat every `lease_seconds / 3` (stopped immediately upon commit), re-verifies its `(job_id, worker_id, attempts)` fence right before uploading to object storage, and commits atomically via `commit_snapshot_and_complete_job(..., update_latest=is_branch_head)`. If a lease expires or an administrator cancels the job, the worker aborts before upload or exits cleanly if fenced at commit without overwriting newer work. On `SIGTERM`, active jobs drain up to `INDEXER_SHUTDOWN_GRACE_SECONDS` and any cancelled active jobs release their DB leases cleanly via shielded `release_job_lease` without burning retry attempts.

Per-job retention prunes DB rows immediately under `repo_lock(repo_id)` while defaulting `immediate_storage_delete=False` so in-flight `302` presigned snapshot redirects (`300s`) and signed portal capability tickets (`3600s`) never race against immediate deletes. Unreferenced snapshot and portal objects (including objects orphaned by worker crashes or late fencing) are swept periodically under dedicated `ORPHAN_GC_LEADER_LOCK_KEY` (`-4540742`) only after they exceed `max(orphan_min_age_seconds, 3600, 2 * lease_seconds)` in age.
