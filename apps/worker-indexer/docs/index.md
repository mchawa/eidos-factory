# `worker-indexer`

Stateless horizontally scalable background indexing worker, LRU Git mirror cache, leader-elected repository poller, and `:8083` ops/metrics server for `eidos-factory` (`apps/worker-indexer/`).

Distribution name: `eidos-factory-worker-indexer` · Import root: `worker_indexer` · Source docs: `apps/worker-indexer/docs/`

## Diátaxis documentation

- **[How-to guides](how-to/index.md)** — run `worker-indexer`, configure mirror budgets, remote embeddings, secret env allowlists, and execute tests.
- **[Reference](reference/index.md)** — modules, public classes, canonical environment variables, operational endpoints (`:8083`), and Prometheus metrics.
- **[Explanation](explanation/index.md)** — incremental snapshot seeding, fenced lease heartbeats, LRU bare mirror eviction, and leader-locked orphan GC.
