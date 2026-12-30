# `worker-indexer` Explanation

## Stateless horizontal scaling without ONNX weights

`worker-indexer` bundles only `git` and plain `eidos-ai==1.4.0` inside `/opt/eidos`—zero ONNX runtime libraries or Harrier model weights live in the worker image. When `server_settings.enable_embeddings` is enabled and `EMBED_SERVICE_URL` is configured, semantic synchronization delegates vector inference over internal HTTP to `svc-embed` (`POST /v1/embed`) and always fails open to `embedding_warning` so AST and BM25 snapshots remain available even if embeddings are unavailable.

## Incremental seeding and clean SQLite exports

Before running `eidos index sync --no-semantic --json`, the builder downloads the repository's latest `zstd` snapshot from `SnapshotStore` and stream-decompresses it into `<worktree>/eidos/.cache/index.db`. Because Python 3.14's `compression.zstd.ZstdError` subclasses `Exception` directly rather than `OSError` or `ValueError`, the seeder catches `zstd.ZstdError` explicitly alongside SQLite header verification and fails open to a clean cold build whenever a prior artifact is missing or corrupt.

After synchronization completes, the builder exports a standalone SQLite database using online `sqlite3.Connection.backup()` with `PRAGMA journal_mode = DELETE`, computes uncompressed and wire SHA-256 digests while streaming `.zst` and deterministic `.gz` files, and addresses objects by immutable content-addressed keys (`snapshots/repo-{repo_id}/{commit_sha}/{schema}_{emb}/{sha256[:16]}/index.db.{zst|gz}`).

## Fenced leases, per-job pruning, and grace-aged orphan GC

Multiple `worker-indexer` replicas claim jobs via PostgreSQL `FOR UPDATE SKIP LOCKED` with per-repo mutual exclusion. Each active job runs a background heartbeat every `lease_seconds / 3`, re-verifies its `(job_id, worker_id, attempts)` fence right before uploading to object storage, and commits atomically via `commit_snapshot_and_complete_job(..., update_latest=is_default_head)`. If a lease expires or an administrator cancels the job, the worker aborts before upload or exits cleanly if fenced at commit without overwriting newer work.

Per-job retention deletes only the S3 object keys explicitly returned by `prune_old_snapshots`. Objects orphaned by worker crashes or late fencing are swept periodically under `POLLER_LEADER_LOCK_KEY` only after they exceed `max(3600, 2 * lease_seconds)` in age.
