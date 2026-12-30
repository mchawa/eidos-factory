# Explanation

Conceptual guides explaining how `eidos-factory` is architected and why key trade-offs were chosen:

- **[System Architecture](architecture.md)** — the four stateless services, shared `factory-core` libraries, and strict container isolation.
- **[Incremental Indexing & Snapshot Pipeline](indexing-pipeline.md)** — how `worker-indexer` seeds prior snapshots, builds SQLite indexes offline-safe, publishes content-addressed `.zst`/`.gz` objects, and garbage-collects orphans safely.
- **[Security, Auth & Isolation](security.md)** — repo-scoped SHA-256 API tokens, AEAD Web Console cookies, SSRF hardening, secret-env denylist/allowlist, zero-SDK policy, and Kubernetes `NetworkPolicy` isolation.
- **[Scaling to 100+ Repositories](scaling.md)** — independent horizontal scaling (`HPA`), presigned S3 offload, commit coalescing, LRU mirror budgets, and leader-elected polling.
- **[Design Decisions](decisions.md)** — rationale behind PostgreSQL `FOR UPDATE SKIP LOCKED`, RustFS + pure-`httpx` SigV4, direct Web Console-to-`api-index` communication, and client-side local query execution.
