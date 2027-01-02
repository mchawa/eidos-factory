# Scaling to 100+ Repositories

Each tier in `eidos-factory` scales along its own axis without shared writable PVCs or vertical bottlenecks.

## Independent Horizontal Scaling (`HPA`)

| Workload | Base Replicas | HPA Range | Bottleneck Metric | Scaling Strategy |
| :--- | :--- | :--- | :--- | :--- |
| `api-index` | `2` | `2..10` | HTTP QPS / CPU (`70%`) | Stateless pods behind L7 load balancer; enable `presigned_redirect_enabled=true` to offload multi-MB snapshot downloads directly to RustFS/S3/CDN. |
| `svc-embed` | `2` | `2..8` | ONNX inference CPU (`70%`) | Stateless DB-free pods with `EMBED_WORKERS` warm subprocesses per pod and bounded `EMBED_MAX_QUEUE_DEPTH` backpressure. Sync Harrier weights from RustFS/S3 (`EMBED_MODEL_S3_PREFIX`) for fast scale-out. |
| `worker-indexer` | `2` | `2..10` | Indexing queue depth & CPU (`75%`) | Stateless workers competing fairly via PostgreSQL `FOR UPDATE SKIP LOCKED`; each pod runs `INDEXER_MAX_CONCURRENCY` slots and bounded `/work` LRU mirrors. |
| `web-console` | `2` | `2+` | Operator SSR traffic | Stateless Node 22 SSR pods with zero shared session store (AEAD cookies). |

## Preventing Thundering Herds Across 100+ Repos

1. **Per-Branch Webhook & Manual Commit Coalescing**: `uq_index_jobs_repo_branch_queued` guarantees at most one queued job per `(repo_id, branch)` regardless of how many commits land during a busy merge window, while `claim_next_job` skips contended `repo_id`s so a busy multi-branch repo can never starve other repositories.
2. **Leader-Elected Bounded-Fanout Concurrent Polling**: Only one `worker-indexer` replica holds `POLLER_LEADER_LOCK_KEY` (`-4540740`) at any time. It checks repositories using bounded concurrency (`INDEXER_POLL_CONCURRENCY`, default `8`) with randomized jitter, batch latest-snapshot lookups (zero N+1 queries), per-repo exponential backoff (`poll_failure_count` + `next_poll_at`), and a deterministic `INDEXER_MAX_MATCHED_BRANCHES_PER_REPO` cap (default `50`, keeping `default_branch` first and incrementing `indexer_poller_branches_capped_total`), enqueuing builds **only** when `git ls-remote --heads` observes a changed tracked branch SHA and pruning snapshots of deleted/untracked branches.
3. **Conditional `304 Not Modified` Before Presign**: Developer workstations and CI jobs polling `GET /v1/repos/{repo_id}/index-snapshot` with `If-None-Match` receive lightweight `304` responses directly from PostgreSQL metadata without touching object storage.
4. **Content-Addressed Object Storage**: Because snapshot keys include `{commit_sha}` and `{uncompressed_sha256[:16]}`, new builds never overwrite objects mid-download and multiple branches pointing at the same commit share S3 objects without duplication, enabling zero-downtime rolling publishes, safe client-side immutable caching for pinned SHAs (`Cache-Control: private, max-age=31536000, immutable` with `Vary: Authorization`), and optional `302` presigned S3/CDN download offload.
5. **Bounded Ephemeral Disk**: `MirrorCache` enforces `INDEXER_MAX_MIRROR_DISK_MB` (default `4096 MiB`) via LRU eviction inside ephemeral `/work` (`emptyDir.sizeLimit: 8Gi`), allowing a cluster of workers to index hundreds of repositories and branches without requiring shared network filesystems.
