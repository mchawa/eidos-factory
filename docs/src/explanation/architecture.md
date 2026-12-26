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
        Planner["Planner Worker (Goose / OpenCode ACP)"]
        Builder["Builder Worker (Goose / OpenCode ACP)"]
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

- **Eidos (`eidos-ai`)** owns specification schemas, AST graph indexing, context slicing, conflict verification, drift/contract/invariant checking, and team memory (`MEM-*`). Every developer workstation and sandbox operates on its own local `eidos/.cache/index.db`, optionally seeded fail-open from read-only compressed snapshots served by `index-service` (`GET /v1/repos/{repo_id}/index-snapshot`) alongside warm `POST /v1/embed` Harrier ONNX embeddings, avoiding SQLite multi-writer contention.
- **PostgreSQL** owns high-churn operational state: ticket routing, leases, retries, unique `DLT-*` / `EXP-*` ID allocation, open-PR blast-radius locks, approval contract hashes, readiness metric fields, audit logs, and runtime configuration (`deployment_mode`, `remote_index_config`, per-repo index settings). `index-service` stays 100% PostgreSQL-free and receives sanitized config via `PUT /v1/admin/config`.
- **Temporal** owns workflow lifecycle, retries, human-approval signals, per-provider concurrency semaphores, and wave scheduling (omitted entirely in standalone **Remote Index Only** mode).
- **Gatekeeper** owns deterministic verification *outside* the agent's writable sandbox so a compromised or hallucinating worker cannot weaken checks or bypass contract approvals.
- **Forge Broker** is the *only* component holding Git push, PR/MR, label, and status write credentials.

## Open-Source Technology Stack

| Layer | Choice | License | Role & Notes |
| :--- | :--- | :--- | :--- |
| **Orchestrator** | `temporalio/temporal` | MIT | Massive concurrent workflows, parent/child wave orchestration, human-approval signals, sharded task queues, and replay auditability (`DEC-SYS-ORCHESTRATOR-TEMPORAL`). Optional when deploying **Remote Index Only** mode. |
| **State & Lock Store** | PostgreSQL | Open source | Operational queue, atomic `DLT-*`/`EXP-*` sequences, cross-PR `delta_locks`, contract hash ledger, run receipts, and Phase 4 readiness metrics. |
| **Sandbox Orchestration** | Local Docker & Kubernetes ephemeral `batch/v1` Jobs (`KubernetesSandboxRunner`, `agent-sandbox` compatible) | Apache-2.0 | `LocalDockerRunner` for single-ticket/local development; `KubernetesSandboxRunner` (`--runner k8s`) for hardened gVisor sandbox Jobs executing `/opt/eidos/bin/eidos_acp_runner.py` with optional read-only snapshot seeding (`eidos/.cache` excluded from patches), per-run nonce patch extraction, and declared provider + MCP + `INDEX_READ_TOKEN` `secretKeyRef` mounts (zero `envFrom`). |
| **Kernel Isolation** | gVisor (`runsc`) *(upgrade path: Kata Containers / Firecracker)* | Open source | Userspace kernel boundary per worker pod so arbitrary builds, installs, or prompt-injected shell commands cannot exploit a shared host kernel. |
| **Factory Config Backend** | PostgreSQL 18 (`factory_settings`, `agent_profiles`, `mcp_servers`, `allocation_rules`, `runtime_leases`) | PostgreSQL / MIT | Zero-restart live configuration in PostgreSQL 18 with revision history, rollback, and env-var-only secrets. |
| **Agent Harness** | ACP-only dual harnesses: `aaif-goose/goose` (`v1.64.0`, Apache-2.0) and `anomalyco/opencode` (`v2.6.7`, MIT) behind `HarnessAdapter` | Apache-2.0 / MIT | Shared self-contained ACP JSON-RPC 2.0 stdio driver (`/opt/eidos/bin/eidos_acp_runner.py` in K8s) with HTTP `mcpServers` injection and deny-by-default `request_permission` enforcement; zero LLM SDK dependencies (`DEC-SYS-ACP-DUAL-HARNESS`). |
| **Governance Substrate** | `eidos-ai==1.2.0` (`"eidos-ai[semantic]==1.2.0"` isolated inside `/opt/eidos` on `index-service`) | MIT | Context slicing, SpecDeltas, AST blast radius, contract parity, invariant bindings, drift detection, team memory, read-only index snapshots, and Harrier ONNX embeddings. |
| **Control-Plane Implementation** | Python 3.14+, `uv`, Typer, Pydantic, SQLModel, `psycopg` v3, Alembic, `orjson`, `fastyaml-rs`, Starlette, Uvicorn, httpx | MIT / Apache-2.0 (`orjson`: MPL-2.0 AND (Apache-2.0 OR MIT); `psycopg`: LGPL-3.0-only) | Aligns with `mchawa/eidos` tooling, SQLAlchemy async + Psycopg v3 default driver, Rust-backed JSON/YAML parsing, and versioned Alembic migrations. |
| **Forge Broker** | `GitHubForgeBroker` & `GitLabForgeBroker` (this repo) | MIT | Centralizes GitHub REST v3 + GraphQL ready toggle (`X-Hub-Signature-256`) and GitLab REST v4 (`X-Gitlab-Token`) writes, push webhook verification, push serialization, rate-limit backoff, and status aggregation. Internal bare Git remote is deferred. |
| **Operator Console** | React Router SSR (`apps/console/`) + dedicated Starlette `apps/console-api/` | MIT | Separate full-stack operator control tower (`:3000`) and internal Ops API (`:8082`) supporting both **Full Software Factory** and Temporal-free **Remote Index Only** (`/index`) modes with `HttpOnly` cookie sessions, SSE live updates, and audited mutating controls. |

## Repository Layout

```text
eidos-factory/
├── .devcontainer/              # VS Code / Codespaces Dev Container (Ubuntu 26.04, Python 3.14, uv, Node 22/pnpm, prek, DinD)
├── pyproject.toml              # Root uv workspace coordinating packages/* and apps/* (standalone package roots)
├── docs/                       # Zensical docs (docs/zensical.toml + docs/src/)
├── eidos/                      # Living specifications, SpecDeltas, design tokens, policies, team memory & eidos.yaml
├── packages/
│   └── factory-core/           # Shared Python core package (eidos-factory-core): cli, config, adapters,
│                               # local/K8s runners, gatekeeper, db (0001-0006, alembic.ini), metrics, scheduler & forge_broker
├── apps/
│   ├── intake/                 # Starlette ticket API + GitHub/GitLab webhook ASGI server (:8080) + Dockerfile
│   ├── index-service/          # DB-free multi-repo snapshot, warm Harrier /v1/embed, webhook & context service (:8081) + Dockerfile
│   ├── console-api/            # Dedicated Console Ops API: full & index-only modes, reads, SSE & controls (:8082) + Dockerfile
│   ├── worker/                 # Temporal workflows, stage executor & worker daemon + Dockerfile & Dockerfile.sandbox
│   └── console/                # Standalone full-stack React Router SSR Operator Console (:3000) + Dockerfile
├── deploy/
│   ├── compose/                # Full (`docker-compose.yml`) and standalone Remote Index (`docker-compose.index.yml`) Compose stacks
│   └── k8s/                    # Cloud-agnostic Kustomize base + `overlays/gvisor` & `overlays/index-only`
├── prek.toml                   # Pre-commit hook configuration
└── tests/                      # Cross-service boundary, policy, manifest, and shared-breaker tests (unit tests live per member)
```
