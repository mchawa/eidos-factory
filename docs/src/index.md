# eidos-factory Documentation

`eidos-factory` is an open-source (MIT), horizontally scalable multi-repository [Eidos](https://github.com/mchawa/eidos) remote index snapshot, static Eidos Portal, and warm embedding platform (default local Harrier ONNX pool or optional OpenAI-compatible HTTP upstream) engineered for **100+ repositories**.

It splits the remote index workload into four focused stateless services (`api-index`, `svc-embed`, `worker-indexer`, and `web-console`) built on **Python 3.14** (`FastAPI`, `Pydantic v2`, `SQLModel`, `Psycopg v3`, `Alembic`, `orjson`, `fastyaml-rs`, `httpx`) and **React Router v8 SSR**, backed by **PostgreSQL 18** and **S3-compatible object storage (Apache-2.0 RustFS, AWS S3, GCS, or Cloudflare R2)**.

## Documentation Map (Scaled Diátaxis)

These docs follow [Diátaxis](https://diataxis.fr/):

| Section | Purpose | Start here |
| :--- | :--- | :--- |
| **How-to guides** | Task-oriented operator and client integration recipes | [How-to overview](how-to/index.md) — Compose, Kubernetes, Web Console, and `mchawa/eidos` client contract |
| **Reference** | Lookup tables for environment variables, PostgreSQL schema, entrypoints, and HTTP APIs | [Reference overview](reference/index.md) — env vars, 10-table schema (`7` `api-index` + `3` `worker-indexer`), entrypoints & OpenAPI contracts |
| **Explanation** | Architecture, incremental build pipeline, trust boundaries, scaling, and rationale | [Overview & Goals](explanation/index.md) — 4-service topology and architectural trade-offs |

## Services & Packages (Local Diátaxis Docs)

Each workspace member maintains its own Diátaxis docs under `<member>/docs/`, mirrored into this site at build time via `uv run python docs/sync_service_docs.py`:

- [`factory-core`](services/factory-core/index.md) (`packages/factory-core/docs/`)
- [`api-index`](services/api-index/index.md) (`apps/api-index/docs/`)
- [`svc-embed`](services/svc-embed/index.md) (`apps/svc-embed/docs/`)
- [`worker-indexer`](services/worker-indexer/index.md) (`apps/worker-indexer/docs/`)
- [`web-console`](services/web-console/index.md) (`apps/web-console/docs/`)

## Relationship to Eidos Living Specs (`eidos/`)

This site hosts **human-facing documentation**. Canonical architectural truth, C4 topology, interface contracts, policies, invariants, and SpecDeltas live inside [`eidos/`](https://github.com/mchawa/eidos-factory/tree/main/eidos):

- System definition: [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md)
- Architecture blueprint: [`ARCH-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/system-architecture.md)
- Policy: [`POL-ZERO-LLM-SDKS`](https://github.com/mchawa/eidos-factory/blob/main/eidos/policies/zero-llm-sdks.md)
- Core domain: [`DOM-REMOTE-INDEXING`](https://github.com/mchawa/eidos-factory/blob/main/eidos/domains/remote-indexing/domain.md)
- Contracts: [`CTR-API-INDEX`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/api-index.md), [`CTR-SVC-EMBED`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/svc-embed.md)

To browse the interactive Eidos Living Web Portal locally:

```bash
eidos portal serve          # http://127.0.0.1:3000 (Zensical uses localhost:8000)
eidos portal build          # writes to dist/portal (separate from docs/site)
```
