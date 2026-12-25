# Locked Architectural Decisions

!!! note "Single source of truth"
    This page is a **navigation index**, not an ADR log. Authoritative decisions, rationales, and rejected alternatives live inside `decisions:` blocks under [`eidos/`](https://github.com/mchawa/eidos-factory/tree/main/eidos) so specs and prose never diverge.

| Decision ID | Summary | Owning Spec |
| :--- | :--- | :--- |
| `DEC-SYS-SEPARATE-EXECUTION-PLANE` | Implement scheduling, sandboxing, contract-hash approval, and forge brokering in `eidos-factory`, invoking `eidos-ai` strictly via CLI (`--json`) and Agent Skills. | [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md) |
| `DEC-SYS-NO-AI-GATEWAY` | Configure models and env-referenced provider API keys directly per role (no LiteLLM / Agent Router proxy). | [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md) |
| `DEC-SYS-HARNESS-GOOSE` | Standardize on Goose (`aaif-goose/goose`, Apache-2.0) supporting `goose run` JSON and `goose acp` stdio behind `HarnessAdapter`. | [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md) |
| `DEC-SYS-ORCHESTRATOR-TEMPORAL` | Standardize on `temporalio/temporal` (MIT) for durable workflows, approval signals, per-provider task-queue semaphores, and delta archival. | [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md) |
| `DEC-SYS-TOPOLOGY-SINGLE-REPO` | Target single-repo conflict serialization first while retaining `repo_id` across PostgreSQL tables, allocators, and lock APIs. | [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md) |
| `DEC-SYS-FORGE-GITHUB-GITLAB` | Ship both `GitHubForgeBroker` (REST v3 + GraphQL ready toggle + `X-Hub-Signature-256`) and `GitLabForgeBroker` (REST v4 + `X-Gitlab-Token`) behind `ForgeBroker`; internal bare Git is deferred. | [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md) |
| `DEC-SYS-HOSTING-COMPOSE-KUSTOMIZE` | Ship Docker Compose and cloud-agnostic Kustomize (+ gVisor overlay) with env overrides and fail-closed Bearer auth (`FACTORY_API_TOKEN`) on intake and index endpoints. | [`SYS-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/system.md) |
| `DEC-ARCH-SINGLE-PR-HASH-GATE` | Option 1 single-PR flow binding maintainer approval to the canonical SHA-256 hash of `mutations` + `expect` (`eidos/spec-approved`). | [`ARCH-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/system-architecture.md) |

To propose a new architectural decision or change an existing one, open a SpecDelta in [`eidos/deltas/`](https://github.com/mchawa/eidos-factory/tree/main/eidos/deltas) rather than adding standalone ADR files.
