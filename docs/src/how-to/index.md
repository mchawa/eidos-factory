# How-to Guides

Task-oriented guides for deploying, operating, and integrating `eidos-factory`:

- **[Deploy with Docker Compose](deploy-compose.md)** — boot PostgreSQL 18, RustFS (`:9000`/`:9001`), automatic migrations + bucket initialization, and all four stateless services on a single host.
- **[Deploy on Kubernetes](deploy-kubernetes.md)** — apply cloud-agnostic Kustomize manifests (`Deployments`, `HPA`, `PDB`, `NetworkPolicies`, split migration Jobs `eidos-factory-migrate-api-index` and `eidos-factory-migrate-worker-indexer`, and bundled RustFS `StatefulSet` or `overlays/external-s3/`).
- **[Operate the Web Console](operator-console.md)** — sign in with AEAD sessions, onboard 100+ repositories via bulk JSON/YAML import, monitor indexing jobs, mint repo-scoped SHA-256 API tokens, and review audit logs.
- **[Client Contract & `mchawa/eidos` Integration](client-integration.md)** — pull immutable snapshots, query warm embeddings, configure `eidos/eidos.yaml`, and implement the companion `mchawa/eidos` CLI features.
