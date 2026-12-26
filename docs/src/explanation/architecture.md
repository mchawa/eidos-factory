# System Architecture

`eidos-factory` separates governance, operational state, workflow durability, deterministic verification, and Git credential ownership across distinct layers. For the canonical C4 diagrams and import boundary rules, see [`ARCH-EIDOS-FACTORY`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/system-architecture.md).

```mermaid
flowchart TD
    Issues["GitHub / GitLab Issues (Optional Intake)"] --> Intake["Intake Server (Starlette / Bearer + HMAC)"]
    API["CLI / Webhook / Batch Intake"] --> Intake
    Intake --> Queue[("PostgreSQL: tickets, spec_allocations, delta_locks, worker_runs")]

    subgraph ControlPlane["Control Plane (MIT / Apache-2.0)"]
        Orch["Durable Orchestrator (Temporal)"]
        IdxSvc["Read-Only Eidos Index Service (per repo @ main_sha)"]
        Gate["Deterministic Gatekeeper (Outside Sandbox)"]
        Broker["Forge Broker (GitHub / GitLab Write Queue)"]
    end

    Queue <--> Orch
    Orch <--> IdxSvc
    Orch -->|"Dispatch w/ per-provider semaphore"| Sandboxes

    subgraph Sandboxes["Isolated Worker Fleet (Docker / K8s agent-sandbox + gVisor)"]
        Planner["Planner Worker (Goose CLI / ACP)"]
        Builder["Builder Worker (Goose CLI / ACP)"]
        Researcher["Researcher Worker (EXP-* Spike)"]
        Reviewer["Independent Reviewer (Read-Only, Alt Model)"]
    end

    Sandboxes -->|"Direct API keys (env)"| Providers["Model Provider APIs"]
    Planner -->|"Draft DLT-* patch"| Gate
    Builder -->|"Code + Spec + Test patch.diff"| Gate
    Researcher -->|"Isolated EXP-* branch patch"| Gate
    Gate -->|"Verified patch & status"| Reviewer
    Reviewer -->|"Exact-head review & status"| Broker
    Gate -->|"Verified branch ops"| Broker

    Broker -->|"Single PR / Wave Batch Merge"| GitHost["GitHub / GitLab (Bare Git deferred)"]
    GitHost -.->|"Post-wave trigger"| Archive["eidos delta archive Job"]
```

## Separation of Responsibilities

- **Eidos (`eidos-ai`)** owns specification schemas, AST graph indexing, context slicing, conflict verification, drift/contract/invariant checking, and team memory (`MEM-*`). Every sandbox operates on its own local `eidos/.cache/index.db`, avoiding SQLite multi-writer contention.
- **PostgreSQL** owns high-churn operational state: ticket routing, leases, retries, unique `DLT-*` / `EXP-*` ID allocation, open-PR blast-radius locks, approval contract hashes, readiness metric fields, and audit logs.
- **Temporal** owns workflow lifecycle, retries, human-approval signals, per-provider concurrency semaphores, and wave scheduling.
- **Gatekeeper** owns deterministic verification *outside* the agent's writable sandbox so a compromised or hallucinating worker cannot weaken checks or bypass contract approvals.
- **Forge Broker** is the *only* component holding Git push, PR/MR, label, and status write credentials.

## Open-Source Technology Stack

| Layer | Choice | License | Role & Notes |
| :--- | :--- | :--- | :--- |
| **Orchestrator** | `temporalio/temporal` | MIT | Massive concurrent workflows, parent/child wave orchestration, human-approval signals, sharded task queues, and replay auditability (`DEC-SYS-ORCHESTRATOR-TEMPORAL`). |
| **State & Lock Store** | PostgreSQL | Open source | Operational queue, atomic `DLT-*`/`EXP-*` sequences, cross-PR `delta_locks`, contract hash ledger, run receipts, and Phase 4 readiness metrics. |
| **Sandbox Orchestration** | Local Docker & Kubernetes ephemeral `batch/v1` Jobs (`KubernetesSandboxRunner`, `agent-sandbox` compatible) | Apache-2.0 | `LocalDockerRunner` for single-ticket/local development; `KubernetesSandboxRunner` (`--runner k8s`) for hardened gVisor sandbox Jobs with per-run nonce patch extraction and single-provider `secretKeyRef`. |
| **Kernel Isolation** | gVisor (`runsc`) *(upgrade path: Kata Containers / Firecracker)* | Open source | Userspace kernel boundary per worker pod so arbitrary builds, installs, or prompt-injected shell commands cannot exploit a shared host kernel. |
| **Factory Config Format** | `warpdotdev/open-factory-spec` v0.1 + `x-eidos:` extension | MIT | Repository-native `factory.yaml` + `workers/<role>/worker.md` + `runners/*.yaml`, avoiding a bespoke YAML format. |
| **Agent Harness** | `aaif-goose/goose` (`goose run` JSON & `goose acp` stdio) behind `HarnessAdapter` | Apache-2.0 | Clean `prompt + context -> patch.diff + exit_code + logs` seam; orchestrator carries zero LLM SDK dependencies (`DEC-SYS-HARNESS-GOOSE`). |
| **Governance Substrate** | `eidos-ai==1.2.0` (`ghcr.io/mchawa/eidos-factory/worker:0.1` + vendored Eidos Agent Skills) | MIT | Context slicing, SpecDeltas, AST blast radius, contract parity, invariant bindings, drift detection, and team memory. |
| **Control-Plane Implementation** | Python 3.14+, `uv`, Typer, Pydantic, SQLModel, `psycopg` v3, Alembic, `orjson`, `fastyaml-rs`, Starlette, Uvicorn, httpx | MIT / Apache-2.0 (`orjson`: MPL-2.0 AND (Apache-2.0 OR MIT); `psycopg`: LGPL-3.0-only) | Aligns with `mchawa/eidos` tooling, SQLAlchemy async + Psycopg v3 default driver, Rust-backed JSON/YAML parsing, and versioned Alembic migrations. |
| **Forge Broker** | `GitHubForgeBroker` & `GitLabForgeBroker` (this repo) | MIT | Centralizes GitHub REST v3 + GraphQL ready toggle (`X-Hub-Signature-256`) and GitLab REST v4 (`X-Gitlab-Token`) writes, push serialization, rate-limit backoff, and status aggregation. Internal bare Git remote is deferred. |
| **Operator Console** | React Router SSR (`web/`) + dedicated Starlette `console_api` | MIT | Separate full-stack operator control tower (`:3000`) and internal Ops API (`:8082`) with `HttpOnly` cookie sessions, SSE live updates, contention/bisection visualizations, and audited mutating controls. |

## Repository Layout

```text
eidos-factory/
├── docs/                       # Zensical docs (docs/zensical.toml + docs/src/)
├── eidos/                      # Living specifications, SpecDeltas, design tokens, policies, team memory & eidos.yaml
├── web/                        # Standalone full-stack React Router SSR Operator Console
├── alembic.ini                 # Alembic config pointing to packaged Psycopg v3 migrations
├── src/eidos_factory/
│   ├── cli.py                  # Typer CLI (info, config, run, spec-hash, register-repo, db-upgrade, serve-*, metrics)
│   ├── config/                 # Open Factory Spec v0.1 + x-eidos Pydantic schema & fastyaml-rs loader
│   ├── adapters/               # HarnessAdapter protocol & GooseAdapter (CLI JSON + ACP stdio)
│   ├── runner/                 # LocalDockerRunner & KubernetesSandboxRunner (isolated clones, single-provider secrets)
│   ├── gatekeeper/             # Canonical contract hashing, approval evaluator, protected paths & holdout
│   ├── db/                     # SQLModel tables, Alembic revisions (0001-0003), Psycopg v3 & FactoryStateStore
│   ├── metrics/                # Phase 4 readiness metrics, ramp gate & WaveCircuitBreaker
│   ├── scheduler/              # SpecIdAllocator, LockManager & WaveBisectCoordinator
│   ├── forge_broker/           # GitHub & GitLab scoped Forge Brokers
│   ├── workflows/              # Temporal SinglePRTicketWorkflow, DeltaArchiveWorkflow, executor & worker
│   ├── intake/                 # Starlette ticket API + GitHub/GitLab webhook ASGI server (:8080)
│   ├── console_api/            # Dedicated Console Ops API: reads, SSE & mutating controls (:8082)
│   └── index_service/          # Read-only Eidos context & blast-radius HTTP service (:8081)
├── workers/                    # Role prompts (triage, planner, builder, researcher, reviewer)
├── runners/                    # Open Factory Spec runner definitions
├── docker/                     # Hardened worker Dockerfile (goose + sha256sum), control-plane Dockerfile & console SSR Dockerfile
├── deploy/
│   ├── compose/                # Local / single-VPS Docker Compose stack + .env.example
│   └── k8s/                    # Cloud-agnostic Kustomize base (incl. migrate Job & worker RBAC) + gVisor overlay
├── factory.yaml                # Repository-native Open Factory Spec v0.1 + x-eidos config
├── prek.toml                   # Pre-commit hook configuration
└── tests/                      # Unit, contract, invariant-bound, and live PostgreSQL 16 integration tests (>=90% coverage)
```
