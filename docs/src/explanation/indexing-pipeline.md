# Incremental Indexing & Snapshot Pipeline

Building AST, symbol-graph, and semantic vector indexes from scratch on every commit across 100+ repositories wastes CPU and embedding capacity. `worker-indexer` makes rebuilds fast, crash-safe, and atomic.

## End-to-End Job Lifecycle

1. **Enqueue & Coalesce**: A GitHub/GitLab push webhook, the leader-elected `git ls-remote` poller, or an operator clicking **Rebuild Now** calls `enqueue_job`. Because `index_jobs` has a partial unique index `uq_index_jobs_repo_queued (repo_id) WHERE status = 'queued'`, rapid bursts of pushes to the same repository coalesce into a single queued job targeting the latest SHA.
2. **Claim & Lock**: Any idle `worker-indexer` slot executes `claim_next_job` (`FOR UPDATE SKIP LOCKED` + `NOT EXISTS (... status = 'running')` + `pg_try_advisory_xact_lock(repo_id)`), transitioning the job to `running` and setting `lease_expires_at`. Partial unique index `uq_index_jobs_repo_running` guarantees at most one concurrent build per repository even across 10+ worker replicas.
3. **Heartbeat Fencing**: A background task calls `heartbeat_job(job_id, worker_id, attempts, lease_seconds)` every `lease_seconds / 3`. If the lease expires or an operator cancels the job, the heartbeat returns `False` and the build aborts immediately.
4. **Bare Mirror LRU + Detached Worktree**: `MirrorCache` maintains shallow bare Git mirrors under `/work/mirrors/repo-{repo_id}.git` bounded by `INDEXER_MAX_MIRROR_DISK_MB` (evicting least-recently-used mirrors when over budget). Credentials come strictly from validated env vars via an ephemeral `0o700` `GIT_ASKPASS` script and hardened git flags (`protocol.ext.allow=never`, `protocol.file.allow=never` on remote fetches, `http.followRedirects=false`, `core.hooksPath=/dev/null`). A temporary detached worktree is checked out under `/work/worktrees/` and always removed in `finally:`.
5. **Incremental Snapshot Seeding**: Before invoking Eidos, `worker-indexer` checks PostgreSQL for the repository's latest snapshot. If present, it downloads `zstd_object_key` from RustFS/S3 and decompresses it into `<worktree>/eidos/.cache/index.db`. Any corrupt stream (`compression.zstd.ZstdError`) or missing object fails open cleanly to a cold build.
6. **Offline-Safe AST + Remote Semantic Sync**:
   - Runs `eidos index sync --no-semantic --json` with a minimal allowlisted environment plus `HF_HUB_OFFLINE=1` and `EIDOS_NO_UPDATE_CHECK=1`.
   - When `server_settings.enable_embeddings=true` and `EMBED_SERVICE_URL` is set, invokes `eidos index semantic sync --json` configured to batch changed chunks to `svc-embed` via `EMBED_INTERNAL_TOKEN`. If `svc-embed` is unavailable or `eidos-ai==1.4.0` lacks remote embedding support, the pipeline records `embedding_warning` and still publishes the complete AST/BM25 snapshot.
7. **Consistent SQLite Export & Compression**: Uses online `sqlite3.Connection.backup()` with `PRAGMA journal_mode = DELETE;` to produce a clean single-file snapshot, compresses it into both `.zst` and `.gz`, computes uncompressed and wire SHA-256 digests, and assigns immutable content-addressed keys:
   ```text
   snapshots/repo-{repo_id}/{commit_sha}/{schema_version}_{emb_ver_or_none}/{uncompressed_sha256[:16]}/index.db.{zst|gz}
   ```
8. **Fenced Upload & Atomic Publish**: After re-verifying the lease heartbeat, `worker-indexer` streams `.zst` and `.gz` to RustFS/S3 with pre-computed `x-amz-content-sha256`, then executes fenced `commit_snapshot_and_complete_job(..., update_latest=is_default_head)`. Default-branch HEAD builds flip `is_latest` atomically; pinned historical rebuilds preserve `is_latest` monotonicity.
9. **Retention Pruning & Grace-Aged Orphan GC**:
   - Immediately after publish, `prune_old_snapshots` removes surplus snapshot rows beyond `max_snapshots` and deletes **only** the returned S3 object keys.
   - Periodically (`INDEXER_ORPHAN_GC_INTERVAL_SECONDS`), the leader replica holding `POLLER_LEADER_LOCK_KEY` lists `snapshots/` in S3 and deletes unreferenced objects strictly older than `max(3600, 2 * lease_seconds)` — guaranteeing in-flight uploads from active workers are never deleted prematurely.
