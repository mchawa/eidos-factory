# eidos-factory Documentation

`eidos-factory` is an open-source (MIT), self-hosted high-concurrency software factory control plane built around [Eidos](https://github.com/mchawa/eidos) living specifications, declarative SpecDeltas (`DLT-*`), and deterministic drift gates.

> **Status:** Phase 4 complete on Python 3.14 (`fastyaml-rs`, `orjson`, `SQLModel`, `Alembic`, `SQLAlchemy[asyncio]`, and `Psycopg v3`).

## Documentation Map (Scaled Diátaxis)

These docs follow [Diátaxis](https://diataxis.fr/), scaled to the sections that carry real content today rather than empty placeholder folders:

| Section | Purpose | Start here |
| :--- | :--- | :--- |
| **How-to guides** | Task-oriented recipes for operators | [How-to overview](how-to/index.md) — Compose, Kubernetes, and concurrency ramp |
| **Reference** | Lookup material for configuration, schema, and interfaces | [Reference overview](reference/index.md) — `factory.yaml`, PostgreSQL schema, CLI & Intake API |
| **Explanation** | Architecture, workflows, security model, scaling, and rationale | [Overview & Goals](explanation/index.md) — migrated from the original `design.md` blueprint |

*A **Tutorials** quadrant will be added once an end-to-end local ticket walkthrough is authored.*

## Services & Packages (Local Diátaxis Docs)

Each workspace member maintains its own Diátaxis docs under `<member>/docs/`, mirrored into this site at build time via `python3 docs/sync_service_docs.py`:

- [`factory-core`](services/factory-core/index.md) (`packages/factory-core/docs/`)
- [`intake`](services/intake/index.md) (`apps/intake/docs/`)
- [`index-service`](services/index-service/index.md) (`apps/index-service/docs/`)
- [`console-api`](services/console-api/index.md) (`apps/console-api/docs/`)
- [`worker`](services/worker/index.md) (`apps/worker/docs/`)
- [`console`](services/console/index.md) (`apps/console/docs/`)

## Relationship to Eidos Living Specs (`eidos/`)

This site is for **human-facing documentation**. Architectural truth, C4 topology, interface contracts, policies, invariants, and SpecDeltas remain strictly inside [`eidos/`](https://github.com/mchawa/eidos-factory/tree/main/eidos) to avoid duplicate sources of truth:

- System definition: [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md)
- Architecture blueprint: [`ARCH-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/system-architecture.md)
- Policies: [`POL-ZERO-LLM-SDKS`](https://github.com/mchawa/eidos-factory/blob/main/eidos/policies/zero-llm-sdks.md)
- Domains: [`DOM-ORCHESTRATION`](https://github.com/mchawa/eidos-factory/blob/main/eidos/domains/orchestration/domain.md), [`DOM-GOVERNANCE`](https://github.com/mchawa/eidos-factory/blob/main/eidos/domains/governance/domain.md)
- Contracts: [`CTR-FACTORY-CLI`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-cli.md), [`CTR-FACTORY-INTAKE-API`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-intake-api.md)

To browse the interactive Eidos Living Web Portal locally:

```bash
eidos portal serve          # http://127.0.0.1:3000 (Zensical uses localhost:8000)
eidos portal build          # writes to dist/portal (separate from docs/site)
```
