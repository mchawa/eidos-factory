---
type: tech/architecture
id: ARCH-EIDOS-FACTORY
title: "Eidos Factory Global System Architecture"
status: active

c4_context:
  actors:
    - "eidos/personas/factory-operator.md"
    - "eidos/personas/autonomous-worker.md"
  external_systems:
    - name: "Eidos CLI (eidos-ai)"
      role: "Deterministic spec validation, AST graph indexing, conflict checking, and drift detection substrate"
      protocol: "CLI Subprocess / JSON"
    - name: "Git Forge (GitHub / GitLab / Bare Git)"
      role: "Source repository hosting, PR/MR spec approval surface, and final merge target"
      protocol: "HTTPS / SSH / API"
    - name: "Model Provider APIs"
      role: "Inference endpoints called directly by isolated worker harnesses using env-referenced API keys"
      protocol: "HTTPS"

import_boundaries:
  tier_rules:
    core:
      deny: ["presentation"]
    service:
      deny: ["presentation"]
    persistence:
      deny: ["presentation", "extensibility"]

decisions:
  - id: DEC-ARCH-SINGLE-PR-HASH-GATE
    title: "Option 1 Single-PR Flow With Canonical SpecDelta Contract Hashing"
    decision: "Planned Mode tickets open one Draft PR containing only the DLT-* spec (`status: in_review`); maintainer approval binds a SHA-256 hash of canonical `mutations` + `expect` blocks to `eidos/spec-approved`, allowing Stage 2 to push code and flip `status: applied` onto the same PR without losing approval."
    rationale: "Keeps `main` history clean (one PR per delivered change), keeps human spec review inside the PR, and fails closed if implementation tampers with the approved contract."
    rejected_alternatives:
      - option: "Two-phase PRs (Spec PR merged to main before Code PR)"
        reason_rejected: "Creates extra metadata-only commits and CI runs per ticket."
      - option: "Draft SpecDeltas stored only in PostgreSQL until code PR"
        reason_rejected: "Moves spec review out of the native PR/MR interface."
---
# Architecture: Eidos Factory Global System Architecture

## 1. Context & Scope

```mermaid
C4Context
  title System Context for Eidos Factory (C4 Level 1)
  Person(operator, "Factory Operator", "Approves Draft PR SpecDeltas and configures factory.yaml")
  Person_Ext(worker, "Autonomous Worker", "Headless ACP/CLI agent executing in isolated gVisor sandbox")
  System(factory, "Eidos Factory", "High-concurrency control plane, conflict locks, and gatekeeper")
  System_Ext(eidos, "Eidos CLI", "Deterministic living spec, AST index, and drift engine")
  System_Ext(forge, "Git Forge", "GitHub, GitLab, or internal bare Git remote")

  Rel(operator, factory, "Configures policies, approves specs")
  Rel(factory, worker, "Dispatches sandboxed tasks with patch-only output")
  Rel(factory, eidos, "Invokes CLI (--json) inside sandboxes and gatekeeper")
  Rel(factory, forge, "Publishes verified PRs and status checks via Forge Broker")
```

## 2. Container Overview (C4 Level 2)

| Container ID | Tier | Status | Source Path |
| :--- | :--- | :--- | :--- |
| `CNT-FACTORY-CLI` | `presentation` | `active` | `packages/factory-core/src/eidos_factory/cli.py` |
| `CNT-FACTORY-ADAPTERS` | `extensibility` | `active` | `packages/factory-core/src/eidos_factory/adapters` |
| `CNT-FACTORY-RUNNER` | `core` | `active` | `packages/factory-core/src/eidos_factory/runner` |
| `CNT-FACTORY-CONFIG` | `core` | `active` | `packages/factory-core/src/eidos_factory/config` |
| `CNT-FACTORY-GATEKEEPER` | `core` | `active` | `packages/factory-core/src/eidos_factory/gatekeeper` |
| `CNT-FACTORY-DB` | `persistence` | `active` | `packages/factory-core/src/eidos_factory/db` |
| `CNT-FACTORY-SCHEDULER` | `core` | `active` | `packages/factory-core/src/eidos_factory/scheduler` |
| `CNT-FACTORY-FORGE-BROKER` | `extensibility` | `active` | `packages/factory-core/src/eidos_factory/forge_broker` |
| `CNT-FACTORY-WORKFLOWS` | `service` | `active` | `apps/worker/src/eidos_factory/workflows` |
| `CNT-FACTORY-INTAKE` | `presentation` | `active` | `apps/intake/src/eidos_factory/intake` |
| `CNT-FACTORY-CONSOLE-API` | `presentation` | `active` | `apps/console-api/src/eidos_factory/console_api` |
| `CNT-FACTORY-CONSOLE-WEB` | `presentation` | `active` | `apps/console/app` |
| `CNT-FACTORY-INDEX-SERVICE` | `service` | `active` | `apps/index-service/src/eidos_factory/index_service` |
| `CNT-FACTORY-METRICS` | `core` | `active` | `packages/factory-core/src/eidos_factory/metrics` |

See [`docs/src/explanation/architecture.md`](../../docs/src/explanation/architecture.md) for the narrative architecture guide, [`workflows.md`](../../docs/src/explanation/workflows.md) for the Option 1 sequence diagram, [`data-model.md`](../../docs/src/reference/data-model.md) for the PostgreSQL schema overview, and [`scaling.md`](../../docs/src/explanation/scaling.md) for the scaling roadmap.
