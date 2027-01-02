---
type: tech/architecture
id: ARCH-EIDOS-FACTORY
title: "Eidos Factory Global System Architecture"
status: active
version: "1.0.0"

c4_context:
  actors:
    - "eidos/personas/factory-operator.md"
    - "eidos/personas/developer-client.md"
  external_systems:
    - name: "Eidos CLI (eidos-ai)"
      role: "Deterministic spec/AST SQLite indexing and static portal build inside worker-indexer (/opt/eidos)"
      protocol: "CLI Subprocess / JSON"
    - name: "Git Forge (GitHub / GitLab)"
      role: "Source repository hosting and authenticated push webhook origin (X-Hub-Signature-256 / X-Gitlab-Token)"
      protocol: "HTTPS / Webhook"
    - name: "S3-Compatible Object Storage (RustFS / S3 / GCS / R2)"
      role: "Immutable content-addressed .zst/.gz SQLite snapshot store and optional Harrier ONNX model cache"
      protocol: "HTTPS / S3 SigV4 Path-Style"
    - name: "OpenAI-Compatible Embedding Endpoint (Optional)"
      role: "Optional external or self-hosted /v1/embeddings HTTP provider (OpenAI, Azure OpenAI, Gemini, Ollama, vLLM, TEI) invoked by svc-embed over httpx + orjson when EMBED_BACKEND=openai_compat (zero LLM SDKs)"
      protocol: "HTTP(S) / JSON"

import_boundaries:
  tier_rules:
    core:
      deny: ["presentation"]
    service:
      deny: ["presentation"]
    persistence:
      deny: ["presentation", "extensibility"]

decisions:
  - id: DEC-ARCH-STATELESS-SERVICES-NO-CROSS-IMPORTS
    title: "Enforce Stateless Service Tiers, Optional [db] Extra, and Zero Cross-Service Python Imports"
    decision: "Place CNT-API-INDEX, CNT-SVC-EMBED, and CNT-WORKER-INDEXER in tier: service (leaving CNT-WEB-CONSOLE in tier: presentation), place CNT-FACTORY-SECURITY and CNT-FACTORY-OBSERVABILITY in tier: core, package DB drivers behind optional eidos-factory-core[db] (omitted from svc-embed), forbid any cross-service Python imports or factory_core imports of apps/*, and launch every service directly via python -m {api_index,svc_embed,worker_indexer} (INV-ARCH-NO-CROSS-SERVICE-IMPORTS)."
    rationale: "Keeps every service independently deployable and horizontally scalable, keeps svc-embed completely DB-free, and avoids static HTTP route-string tier collisions on shared POST /v1/embed without any ratchet baseline."
    rejected_alternatives:
      - option: "Place CNT-API-INDEX in tier: presentation and add a ratchet baseline for shared POST /v1/embed"
        reason_rejected: "Introduces unnecessary tier-boundary exceptions when all three backend HTTP/worker daemons belong cleanly in tier: service."
      - option: "Share code by importing api_index modules directly from worker_indexer"
        reason_rejected: "Couples container images and breaks strict service build isolation."
  - id: DEC-ARCH-ISOLATED-EMBED-POOL
    title: "Run Direct Harrier ONNX Runtime Inside DB-Free svc-embed Worker Subprocesses"
    decision: "Declare onnxruntime, tokenizers, and numpy strictly in apps/svc-embed/pyproject.toml, run a bounded pool of K persistent python -m svc_embed.services.harrier stdio JSON-lines subprocesses (4 MiB StreamReader, bounded stderr drain, crash respawn, bounded queue backpressure, separate startup/request timeouts), and download pinned Harrier artifacts directly over httpx in model_seed with zero eidos-ai CLI wrapper, protected by EMBED_INTERNAL_TOKEN and Kubernetes NetworkPolicy."
    rationale: "Removes the unnecessary eidos index embed-worker CLI dependency while keeping factory-core, api-index, worker-indexer, and web-console completely free of ML/ONNX/HF dependencies (POL-ZERO-LLM-SDKS), preventing cold model-load latency on queries, and preserving native crash containment and killable 504 timeouts."
    rejected_alternatives:
      - option: "Install eidos-ai[semantic] under /opt/eidos and wrap eidos index embed-worker"
        reason_rejected: "Couples svc-embed to an unreleased eidos CLI subcommand and workaround staging even though svc-embed can load the pinned ONNX model directly."
      - option: "Load ONNX in-process inside FastAPI request threads"
        reason_rejected: "Loses native crash isolation for ONNX Runtime segfaults/OOMs and prevents killing hung inference batches on 504 timeouts."
      - option: "Embed Harrier ONNX weights directly inside worker-indexer pods"
        reason_rejected: "Duplicates multi-hundred-MB model memory across every background Git indexing pod."
  - id: DEC-ARCH-INCREMENTAL-SNAPSHOT-PIPELINE
    title: "Incremental Prior-Snapshot Seeding, Content-Addressed Uploads, and Fenced Atomic Commits"
    decision: "Run worker-indexer with a PostgreSQL 18 FOR UPDATE SKIP LOCKED queue enforced by uq_index_jobs_repo_running (at-most-one running build per repo) and uq_index_jobs_repo_branch_queued (per-(repo_id, branch) commit coalescing), seeding prior .zst snapshots from S3/RustFS before incremental eidos index sync + fail-open remote semantic sync and optional fail-open static portal build, uploading content-addressed immutable snapshot and portal objects before fenced (id, worker_id, attempts) atomic PG snapshot commits, and sweeping unreferenced aged objects asynchronously under dedicated ORPHAN_GC_LEADER_LOCK_KEY with a minimum grace age."
    rationale: "Eliminates concurrent per-repo race conditions, zombie-worker overwrites, and in-flight orphan deletion races while keeping rebuilds fast across 100+ repositories."
    rejected_alternatives:
      - option: "Run global S3 orphan cleanup after every completed job without an age window"
        reason_rejected: "Races with concurrent workers uploading artifacts prior to committing their snapshot rows to PostgreSQL."
      - option: "Overwrite a mutable latest.zst object key in place"
        reason_rejected: "Corrupts concurrent streaming readers and defeats immutable ETag/SHA-256 verification."
---
# Architecture: Eidos Factory Global System Architecture

## 1. Context & Scope

```mermaid
C4Context
  title System Context for Eidos Factory (C4 Level 1)
  Person(operator, "Factory Operator", "Manages 100+ repos, bulk imports, indexing jobs, scoped tokens, and settings")
  Person(developer, "Developer / CI Client", "Pulls immutable per-SHA index snapshots and queries warm embeddings")
  System(factory, "Eidos Factory", "Stateless multi-repo index snapshot & warm embedding platform")
  System_Ext(eidos, "Eidos CLI", "Deterministic AST/spec SQLite indexing and static portal build in worker-indexer")
  System_Ext(forge, "GitHub / GitLab", "Git repository host and authenticated push webhook sender")
  System_Ext(s3, "RustFS / S3 Object Storage", "Immutable content-addressed .zst/.gz snapshot store and optional Harrier model cache")
  System_Ext(openai_embed, "OpenAI-Compatible Provider", "Optional /v1/embeddings HTTP upstream when EMBED_BACKEND=openai_compat")

  Rel(operator, factory, "Configures repos, tokens, jobs, and settings via Web Console")
  Rel(developer, factory, "Downloads snapshots and requests embeddings with scoped read tokens")
  Rel(factory, eidos, "Runs incremental indexing and portal builds in worker-indexer")
  Rel(forge, factory, "Delivers signed push webhooks; serves shallow Git mirrors")
  Rel(factory, s3, "Streams immutable snapshots and syncs optional Harrier model cache")
  Rel(factory, openai_embed, "Optional zero-SDK httpx /v1/embeddings calls from svc-embed")
```

## 2. Container Overview (C4 Level 2)

All three Python services under `apps/{api-index,svc-embed,worker-indexer}/` run on FastAPI + Pydantic v2 + `orjson` + `httpx` with direct `python -m` stdlib `argparse` entrypoints (zero `typer`/`rich` wrapper CLI), follow a uniform layered layout (`src/<pkg>/{config,api,services,db,repositories}/`, app-root `openapi.yaml` for HTTP contracts, independent autogenerated SQLModel Alembic suites under `alembic/{alembic.ini,migrations/}` with isolated `version_table`s, sibling `exclude_tables` filtering, zero raw `.sql` files, and zero cross-service foreign keys per stateful service, per-app `scripts/` providing POSIX `{migrate.sh,makemigrations.sh}` or `.gitkeep`, and `config/.env.example`), and depend strictly on table-free `packages/factory-core` (`eidos-factory-core[db]` for `api-index` & `worker-indexer`; plain `eidos-factory-core` with zero DB drivers installed for `svc-embed`) with zero cross-service imports (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`). `apps/web-console/` centralizes typed server environment loading in `app/config/env.server.ts` alongside `config/.env.example` and `scripts/.gitkeep`, and local Compose deployments split infrastructure (`deploy/compose/docker-compose.infra.yml`) from applications (`deploy/compose/docker-compose.apps.yml`) over the shared `eidos-factory` network.

| Container ID | Tier | Status | Source Path |
| :--- | :--- | :--- | :--- |
| `CNT-FACTORY-DB` | `persistence` | `active` | `packages/factory-core/src/factory_core/db` |
| `CNT-FACTORY-STORAGE` | `persistence` | `active` | `packages/factory-core/src/factory_core/storage` |
| `CNT-FACTORY-SECURITY` | `core` | `active` | `packages/factory-core/src/factory_core/security` |
| `CNT-FACTORY-OBSERVABILITY` | `core` | `active` | `packages/factory-core/src/factory_core/{__init__,version}.py`, `observability` |
| `CNT-API-INDEX` | `service` | `active` | `apps/api-index/src/api_index`, `apps/api-index/alembic` |
| `CNT-SVC-EMBED` | `service` | `active` | `apps/svc-embed/src/svc_embed` |
| `CNT-WORKER-INDEXER` | `service` | `active` | `apps/worker-indexer/src/worker_indexer`, `apps/worker-indexer/alembic` |
| `CNT-WEB-CONSOLE` | `presentation` | `active` | `apps/web-console/app`, `apps/web-console/server.mjs`, `apps/web-console/server.d.mts` |

See [`docs/src/explanation/architecture.md`](../../docs/src/explanation/architecture.md), [`indexing-pipeline.md`](../../docs/src/explanation/indexing-pipeline.md), [`security.md`](../../docs/src/explanation/security.md), and [`data-model.md`](../../docs/src/reference/data-model.md) for detailed narrative and reference docs.
