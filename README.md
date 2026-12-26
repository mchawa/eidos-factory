# eidos-factory

Open-source (MIT) high-concurrency software factory control plane built around [Eidos](https://github.com/mchawa/eidos) living specifications, declarative SpecDeltas (`DLT-*`), and deterministic drift gates.

This repository is itself governed by Eidos under [`eidos/`](eidos/) and follows the same Python / `uv` / `ruff` / `ty` / `pytest` / `prek` conventions as `mchawa/eidos`.

> **Status:** Phase 4 + Operator Console complete on Python 3.14 (`fastyaml-rs`, `orjson`, `SQLModel`, `Alembic` + `SQLAlchemy[asyncio]` + `Psycopg v3`) and full-stack React Router SSR (`web/`). Includes local Docker and Kubernetes ephemeral Job (`gVisor`) `goose` runners, Temporal workflows & worker daemon, concrete `FactoryStageExecutor` + holdout gate + readiness metrics/ramp, GitHub + GitLab Forge Brokers, single-repo conflict locks & wave-bisect coordinator, `intake` HTTP server, dedicated `console-api` + React Router `console` web app with mutating controls, read-only `index_service`, Docker Compose, and cloud-agnostic Kustomize manifests. See [`docs/src/`](docs/src/index.md) for the full documentation (Zensical + scaled Diátaxis).

## Core Principles

- **Open-source stack (MIT / Apache-2.0 / BSD-3-Clause; `orjson` is MPL-2.0 AND (Apache-2.0 OR MIT), `psycopg` v3 is LGPL-3.0-only)** — no open-core SaaS control planes or vendor lock-in.
- **Zero modifications to `eidos-ai` core** — Eidos stays a deterministic, zero-AI CLI substrate (`DEC-SYS-ZERO-AI-SUBSTRATE` / `POL-ZERO-AI-CALL-DEPENDENCY`).
- **Zero LLM SDKs in the control plane** — enforced by `POL-ZERO-LLM-SDKS` (`INV-POL-ZERO-LLM-SDKS`); models run in spawned headless `goose` (`aaif-goose/goose`, Apache-2.0) workers with env-referenced API keys.
- **Single-PR Spec Approval (Option 1)** — Draft PR/MR with `DLT-*` spec (`status: in_review`) → human approval bound to canonical SHA-256 hash of `mutations` + `expect` → Stage 2 code + `status: applied` pushed to the same PR/MR → verify, review, and merge.
- **Both GitHub & GitLab** — scoped `GitHubForgeBroker` (REST v3 + GraphQL ready toggle + `X-Hub-Signature-256`) and `GitLabForgeBroker` (REST v4 + `X-Gitlab-Token`).
- **Designed for 1,000+ parallel issues** — Temporal orchestration, gVisor-isolated Kubernetes sandboxes, central PostgreSQL queue & blast-radius locks, brokered Git writes, wave-bisect merging, and a standalone React Router Operator Console.

## Repository Layout

```text
eidos-factory/
├── docs/                       # Zensical documentation site (docs/zensical.toml + docs/src/)
├── eidos/                      # Living specifications, SpecDeltas, design tokens, policies, team memory & eidos.yaml
├── web/                        # Standalone full-stack React Router SSR Operator Console (TypeScript + Vitest)
├── alembic.ini                 # Alembic config pointing to packaged Psycopg v3 migrations
├── src/eidos_factory/
│   ├── cli.py                  # Typer CLI (info, config, run, spec-hash, register-repo, db-upgrade, serve-*, metrics)
│   ├── config/                 # Open Factory Spec v0.1 + x-eidos Pydantic schema & fastyaml-rs loader
│   ├── adapters/               # HarnessAdapter protocol & GooseAdapter (CLI JSON + ACP stdio)
│   ├── runner/                 # LocalDockerRunner & KubernetesSandboxRunner (isolated clones, single-provider secrets)
│   ├── gatekeeper/             # Canonical contract hashing, approval evaluator, protected paths & holdout
│   ├── db/                     # SQLModel tables, Alembic revisions (0001-0003), Psycopg v3 & FactoryStateStore
│   ├── scheduler/              # SpecIdAllocator, LockManager & WaveBisectCoordinator
│   ├── forge_broker/           # GitHub & GitLab scoped Forge Brokers
│   ├── workflows/              # Temporal SinglePRTicketWorkflow, DeltaArchiveWorkflow, executor & worker
│   ├── intake/                 # Starlette ticket API + GitHub/GitLab webhook ASGI server (:8080)
│   ├── console_api/            # Dedicated Console Ops API: reads, SSE, blast-radius & mutations (:8082)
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

## Quickstart (Development)

```bash
uv sync
uv run eidos-factory info
uv run eidos-factory config validate factory.yaml
uv run eidos-factory spec-hash eidos/deltas/dlt-2026-002-add-temporal-9ee1.md

# Lint, format, typecheck, and test
uv run ruff check src tests
uv run ruff format --check src tests
uv run ty check
uv run pytest --cov --cov-report=term-missing
```

## Hosting

### Option A: Docker Compose (Local / Single-VPS)

```bash
cp deploy/compose/.env.example deploy/compose/.env
# Edit .env (set POSTGRES_PASSWORD, DATABASE_URL, FACTORY_API_TOKEN, and GitHub/GitLab creds)
docker compose -f deploy/compose/docker-compose.yml up --build -d
```

The `migrate` service automatically runs `eidos-factory db-upgrade && eidos-factory register-repo --config /config/factory.yaml`, and `intake` waits until both `migrate` completes and `temporal` passes its healthcheck. Override `DATABASE_URL`, `TEMPORAL_ADDRESS`, and `TEMPORAL_NAMESPACE` in `.env` to point at existing external PostgreSQL or Temporal instances. For local Docker sandboxes, run `uv run eidos-factory serve-worker --config factory.yaml --repo . --runner local-docker --reviewer-provider openai --reviewer-model gpt-5` directly on the Docker host against the Compose stack.

### Option B: Kubernetes (Cloud-Agnostic Kustomize)

```bash
# 1. Create control-plane and worker secrets (never commit real values)
kubectl create namespace eidos-factory
kubectl create configmap eidos-factory-yaml -n eidos-factory --from-file=factory.yaml=./factory.yaml
# Set REPO_CLONE_URL in deploy/k8s/base/configmap.yaml for the index-service and worker clone-repo initContainers
# Populate and apply deploy/k8s/base/secret.example.yaml (or use External Secrets / sealed-secrets)

# 2. Apply base manifests (includes migrate-job.yaml, least-privilege worker.yaml RBAC, and NetworkPolicies)
kubectl apply -k deploy/k8s/base
kubectl apply -k deploy/k8s/overlays/gvisor

# 3. Or run migrations and repo registration directly from a workstation:
DATABASE_URL="postgresql://eidos:<password>@<host>:5432/eidos_factory" uv run eidos-factory db-upgrade
DATABASE_URL="postgresql://eidos:<password>@<host>:5432/eidos_factory" uv run eidos-factory register-repo --config factory.yaml
# Upgrading an existing pre-Alembic initdb.d/psql database? Stamp once first:
# DATABASE_URL="postgresql://eidos:<password>@<host>:5432/eidos_factory" uv run alembic stamp 0002  # or 0001 if only 001 ran
```

### Phase 4: Concurrency Ramp & Worker Topology

```bash
# Inspect worker task-queue and Kubernetes runner topology without connecting
uv run eidos-factory serve-worker --config factory.yaml --runner k8s --dry-run

# Evaluate the 4 core readiness metrics and ramp ladder (5 -> 25 -> 100 -> 500 -> 1000)
uv run eidos-factory metrics --input samples.json --current-concurrency 5 --json
```

*(Note: `index-service` and `worker` use writable `emptyDir` mounts at `/repo` populated by their `clone-repo` initContainers for `eidos/.cache/index.db` WAL mode. PostgreSQL 16 + Alembic + Psycopg v3 integration tests run live in GitHub Actions; `docker build`, `docker compose up`, and `kubectl apply -k` require a live Docker/Kubernetes runtime and are validated structurally in unit tests.)*

## Living Specifications (`eidos/`)

- System definition: [`eidos/system.md`](eidos/system.md) (`SYS-EIDOS-FACTORY`)
- Architecture blueprint: [`eidos/architecture/system-architecture.md`](eidos/architecture/system-architecture.md) (`ARCH-EIDOS-FACTORY`)
- Policies: [`POL-ZERO-LLM-SDKS`](eidos/policies/zero-llm-sdks.md)
- Domains: [`DOM-ORCHESTRATION`](eidos/domains/orchestration/domain.md), [`DOM-GOVERNANCE`](eidos/domains/governance/domain.md)
- Contracts: [`CTR-FACTORY-CLI`](eidos/architecture/contracts/factory-cli.md), [`CTR-FACTORY-INTAKE-API`](eidos/architecture/contracts/factory-intake-api.md)

## License

Licensed under the [MIT License](LICENSE).
