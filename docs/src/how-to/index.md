# How-to Guides

Task-oriented recipes for deploying and operating `eidos-factory`.

- [Deploy with Docker Compose](deploy-compose.md) — bring up the local or single-VPS control-plane stack
- [Deploy on Kubernetes](deploy-kubernetes.md) — apply cloud-agnostic Kustomize manifests, gVisor isolation, and Alembic migrations
- [Deploy Remote Index (Standalone)](deploy-index-standalone.md) — run multi-repo Eidos index snapshots and warm Harrier ONNX embeddings with zero Temporal, workers, or LLM keys
- [Operate the Factory Console](operator-console.md) — run the standalone React Router SSR operator console and Console Ops API
- [Evaluate Readiness & Ramp Concurrency](ramp-concurrency.md) — inspect worker topology and gate scaling along `5 -> 25 -> 100 -> 500 -> 1,000`
