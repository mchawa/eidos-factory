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
  ratchet_baseline:
    - source: "CNT-FACTORY-WORKFLOWS"
      target: "CNT-FACTORY-CONSOLE-API"
      max_imports: 1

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
  - id: DEC-ARCH-BLAST-RADIUS-ROUTE-COLLISION
    title: "Record 1-Entry Ratchet Baseline for eidos-ai Same-Path HTTP Matcher False Positive"
    decision: "Keep POST /v1/blast-radius unchanged on both CNT-FACTORY-INDEX-SERVICE (service) and CNT-FACTORY-CONSOLE-API (presentation), and record ratchet_baseline for CNT-FACTORY-WORKFLOWS -> CNT-FACTORY-CONSOLE-API (count 1) until eidos-ai disambiguates same-path ast_http links by base URL."
    rationale: "At runtime HttpIndexBlastRadiusClient connects exclusively to http://index-service:8081 (enforced by K8s NetworkPolicy worker-egress and index-service-ingress); console-api is never called by worker. The tier_rules edge occurs solely because eidos-ai==1.2.0 links literal POST /v1/blast-radius strings to all matching containers."
    rejected_alternatives:
      - option: "Rename index-service's endpoint to POST /v1/index/blast-radius"
        reason_rejected: "Introduces a breaking API route change across index-service, console-api, worker, and docs solely to work around a static route-string collision."
      - option: "Weaken tier_rules.service.deny(presentation)"
        reason_rejected: "Disables real architectural boundary enforcement across all service-tier containers."
---
# Architecture: Eidos Factory Global System Architecture

## 1. Context & Scope

```mermaid
C4Context
  title System Context for Eidos Factory (C4 Level 1)
  Person(operator, "Factory Operator", "Approves Draft PR SpecDeltas and manages factory configuration in PostgreSQL 18")
  Person_Ext(worker, "Autonomous Worker", "Headless ACP agent executing in isolated gVisor sandbox")
  System(factory, "Eidos Factory", "High-concurrency control plane, conflict locks, and gatekeeper")
  System_Ext(eidos, "Eidos CLI", "Deterministic living spec, AST index, and drift engine")
  System_Ext(forge, "Git Forge", "GitHub, GitLab, or internal bare Git remote")

  Rel(operator, factory, "Configures policies, approves specs")
  Rel(factory, worker, "Dispatches sandboxed tasks with patch-only output")
  Rel(factory, eidos, "Invokes CLI (--json) inside sandboxes and gatekeeper")
  Rel(factory, forge, "Publishes verified PRs and status checks via Forge Broker")
```

## 2. Container Overview (C4 Level 2)

All four Python services under `apps/{intake,index-service,console-api,worker}/` depend solely on `packages/factory-core` (`factory_core`) — zero cross-service imports or peer-service `pyproject.toml` dependencies are permitted (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`). Shared `temporalio`-free workflow DTOs, names, queue helpers, and index protocols live in `CNT-FACTORY-CONTRACTS` (`factory_core.contracts`).

| Container ID | Tier | Status | Source Path |
| :--- | :--- | :--- | :--- |
| `CNT-FACTORY-CLI` | `presentation` | `active` | `packages/factory-core/src/factory_core/cli.py` |
| `CNT-FACTORY-CONTRACTS` | `core` | `active` | `packages/factory-core/src/factory_core/contracts` |
| `CNT-FACTORY-ADAPTERS` | `extensibility` | `active` | `packages/factory-core/src/factory_core/adapters` |
| `CNT-FACTORY-RUNNER` | `core` | `active` | `packages/factory-core/src/factory_core/runner` |
| `CNT-FACTORY-CONFIG` | `core` | `active` | `packages/factory-core/src/factory_core/config` |
| `CNT-FACTORY-GATEKEEPER` | `core` | `active` | `packages/factory-core/src/factory_core/gatekeeper` |
| `CNT-FACTORY-DB` | `persistence` | `active` | `packages/factory-core/src/factory_core/db` |
| `CNT-FACTORY-SCHEDULER` | `core` | `active` | `packages/factory-core/src/factory_core/scheduler` |
| `CNT-FACTORY-FORGE-BROKER` | `extensibility` | `active` | `packages/factory-core/src/factory_core/forge_broker` |
| `CNT-FACTORY-WORKFLOWS` | `service` | `active` | `apps/worker/src/worker` |
| `CNT-FACTORY-INTAKE` | `presentation` | `active` | `apps/intake/src/intake` |
| `CNT-FACTORY-CONSOLE-API` | `presentation` | `active` | `apps/console-api/src/console_api` |
| `CNT-FACTORY-CONSOLE-WEB` | `presentation` | `active` | `apps/console/app` |
| `CNT-FACTORY-INDEX-SERVICE` | `service` | `active` | `apps/index-service/src/index_service` |
| `CNT-FACTORY-METRICS` | `core` | `active` | `packages/factory-core/src/factory_core/metrics` |

See [`docs/src/explanation/architecture.md`](../../docs/src/explanation/architecture.md) for the narrative architecture guide, [`workflows.md`](../../docs/src/explanation/workflows.md) for the Option 1 sequence diagram, [`data-model.md`](../../docs/src/reference/data-model.md) for the PostgreSQL schema overview, and [`scaling.md`](../../docs/src/explanation/scaling.md) for the scaling roadmap.
