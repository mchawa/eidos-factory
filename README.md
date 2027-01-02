# eidos-factory

Open-source (MIT), horizontally scalable multi-repository [Eidos](https://github.com/mchawa/eidos) remote index snapshot, static Eidos Portal, and warm embedding platform (default local Harrier ONNX pool or OpenAI-compatible HTTP upstream) designed for **100+ repositories** with multi-branch tracking, GitHub Org / GitLab Group auto-discovery, and reusable Forge credential profiles.

This repository is governed by Eidos living specifications under [`eidos/`](eidos/) and follows modern Python 3.14 (`uv`, `ruff`, `ty`, `pytest`, `prek`) and React Router v8 SSR (`pnpm`, Tailwind v4, shadcn/ui, Vitest) conventions.

## Architecture at a Glance

Four focused, stateless, horizontally scalable services backed by **PostgreSQL 18** and **S3-compatible object storage (Apache-2.0 RustFS, AWS S3, GCS, or Cloudflare R2)**:

- **`apps/api-index` (`:8081`)** — Stateless client, static portal, webhook, embed-proxy, and admin HTTP API (`CTR-API-INDEX` `1.3.0`). Serves immutable per-branch SQLite index snapshots (direct streaming with `Cache-Control: private` + `Vary: Authorization` or optional `302` presigned S3 redirects with `ETag`/`304`), serves sandboxed static Eidos Portals (`CSP: sandbox allow-scripts` + short-lived HMAC capability tickets), proxies `POST /v1/embed`, verifies GitHub/GitLab push webhooks, and exposes `/v1/admin/*` (including credential profiles and org/group discovery sources) for the Web Console. Contains **zero `git`, zero `eidos` CLI, and zero ONNX weights**.
- **`apps/svc-embed` (`:8082`)** — 100% PostgreSQL-free stateless warm embedding service supporting two backends behind the same internal HTTP contract (`EMBED_INTERNAL_TOKEN`): the default local Harrier ONNX pool (`EMBED_BACKEND=harrier`, running `K` persistent `python -m svc_embed.services.harrier` subprocesses with `onnxruntime`, `tokenizers`, and `numpy` directly in `apps/svc-embed`, cgroup-aware thread caps, non-blocking startup sync/warmup, bounded backpressure queues, crash respawn, and optional startup model-cache sync from RustFS/S3) or a model-agnostic OpenAI-compatible HTTP upstream (`EMBED_BACKEND=openai_compat` over plain `httpx` + `orjson` with zero LLM SDKs for OpenAI, Azure OpenAI, Gemini, Ollama, vLLM, or TEI, skipping local ONNX and S3 model sync).
- **`apps/worker-indexer` (`:8083` ops/metrics)** — Stateless background Git + Eidos indexer, leader-elected repository poller, and GitHub Org / GitLab Group auto-discovery runner. Claims coalesced per-branch jobs from PostgreSQL via `FOR UPDATE SKIP LOCKED`, resolves PAT or permission-scoped GitHub App credential profiles, seeds incremental builds from prior snapshots, runs `git` + plain `eidos-ai==1.4.0` (zero local ONNX weights; offloads embeddings to `svc-embed`), builds optional static Eidos Portals, publishes content-addressed `.zst`/`.gz` snapshots and immutable portal bundles to RustFS/S3, and runs grace-aged orphan GC under a dedicated leader lock.
- **`apps/web-console` (`:3000`)** — React Router v8 SSR Operator Web Console served via custom `server.mjs` (redacting `/portal/<ticket>` access logs and enforcing global security/`no-store` headers), talking directly to `api-index` `/v1/admin/*` over server-side AEAD-encrypted `HttpOnly; SameSite=Strict` session cookies (`__Host-`-prefixed when secure, with same-origin CSRF checks). Manages 100+ multi-branch repositories (including bulk JSON/YAML import), reusable credential profiles, org/group discovery sources, indexing jobs, per-branch portal history, repo-scoped SHA-256 API tokens, global settings, live storage/embed health, and audit logs.

## Core Principles

- **Open-source stack (MIT / Apache-2.0 / BSD-3-Clause)** — PostgreSQL 18, RustFS (Apache-2.0), Python 3.14 (`FastAPI`, `Pydantic v2`, `SQLModel`, `Alembic`, `SQLAlchemy[asyncio]`, `Psycopg v3`, `orjson`, `fastyaml-rs`, `httpx`), and React Router v8 SSR.
- **Zero LLM SDKs & isolated ONNX runtime** — enforced by `POL-ZERO-LLM-SDKS` (`INV-POL-ZERO-LLM-SDKS`); zero LLM SDKs anywhere (even `EMBED_BACKEND=openai_compat` uses plain `httpx` + `orjson` + stdlib), and Harrier ONNX deps (`onnxruntime`, `tokenizers`, `numpy`) stay isolated strictly inside `apps/svc-embed`.
- **Zero cross-service imports** — enforced by `INV-ARCH-NO-CROSS-SERVICE-IMPORTS`; `api_index`, `svc_embed`, and `worker_indexer` share only `packages/factory-core/`, and `svc_embed` never imports `factory_core.db`.
- **Repo-scoped SHA-256 API tokens** — DB-managed `api_tokens` + `api_token_repos` (`read`|`admin`, `all_repos`|`selected_repos`, expiration, revocation, per-token rate limiting) plus bootstrap `ADMIN_API_TOKEN`.
- **Client-side local query execution** — developers pull immutable `index.db` snapshots once per commit and run `eidos context`, `eidos index`, and `blast-radius` locally with millisecond latency; `api-index` never executes remote context or blast-radius queries server-side.

## Repository Layout

```text
eidos-factory/
├── .devcontainer/              # VS Code / Codespaces Dev Container (Ubuntu 26.04, Python 3.14, uv, Node 22/pnpm, prek, DinD, kubectl, helm, kubeconform)
├── pyproject.toml              # Root uv workspace coordinating packages/* and apps/*
├── docs/                       # Zensical documentation site (docs/zensical.toml + docs/src/)
├── eidos/                      # Living specifications, SpecDeltas, design tokens, policies, team memory & eidos.yaml
├── packages/
│   └── factory-core/           # Table-free shared Python substrate (eidos-factory-core, optional [db] extra):
│                               # db (PostgreSQL 18 engine/session, generic Alembic helpers, immutable record types — zero tables/migrations),
│                               # storage (S3/RustFS SigV4 + FS), security (SSRF guard, secret-env denylist/allowlist, redaction),
│                               # observability (Prometheus + JSON logs) & docs/
├── apps/
│   ├── api-index/              # Stateless HTTP API (:8081): openapi.yaml, alembic/{alembic.ini,migrations/}, scripts/{migrate.sh,makemigrations.sh}, src/api_index/{config,api,services,repositories,db}/, config/.env.example, tests/, docs/, Dockerfile
│   ├── svc-embed/              # DB-free warm embedding service (:8082; Harrier ONNX or OpenAI-compat HTTP): openapi.yaml, scripts/, src/svc_embed/{config,api,services}/, config/.env.example, tests/, docs/, Dockerfile
│   ├── worker-indexer/         # Stateless Git + Eidos indexer & poller (:8083): alembic/{alembic.ini,migrations/}, scripts/{migrate.sh,makemigrations.sh}, src/worker_indexer/{config,api,services,repositories,db}/, config/.env.example, tests/, docs/, Dockerfile
│   └── web-console/            # React Router v8 SSR Operator Web Console (:3000): scripts/, app/{config,routes,components,lib}/, config/.env.example, tests/, docs/, Dockerfile
├── deploy/
│   ├── compose/                # Split Docker Compose stacks (docker-compose.infra.yml + docker-compose.apps.yml & .env.{infra,apps}.example)
│   ├── helm/eidos-factory/     # Versioned Helm v3 chart (values.schema.json, optional Argo CD/Helm hooks, VictoriaStack & Grafana dashboards)
│   └── k8s/                    # Cloud-agnostic Kustomize base (Deployments, HPA, PDB, NetworkPolicies, RustFS) + overlays/external-s3/
├── prek.toml                   # Pre-commit hooks (ruff, uv-lock, gitleaks, typos, shellcheck, actionlint, zizmor)
└── tests/                      # Cross-service boundary, zero-SDK policy, and deployment isolation tests
```

## Quickstart (Development)

Open the repository in a **Dev Container** / **GitHub Codespace** (`.devcontainer/devcontainer.json` installs Python 3.14 via `uv 0.13.13`, locked Python workspace + dev/docs groups, pinned `eidos-ai==1.4.0`, Node 22 / `pnpm 12.21.0`, `prek`, Docker-in-Docker, `kubectl 1.38.0`, `helm 4.3.3`, and `kubeconform v0.8.0`), or run locally:

```bash
uv sync --all-groups
uv run python -m api_index.db.migrate --help
uv run python -m worker_indexer.db.migrate --help
uv run python -m api_index --help

# Lint, format, typecheck, and test Python workspace
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run pytest --cov --cov-report=term-missing

# Typecheck, test, and build Web Console
pnpm --dir apps/web-console install --frozen-lockfile
pnpm --dir apps/web-console run typecheck
pnpm --dir apps/web-console run test
pnpm --dir apps/web-console run build

# Build documentation site locally
uv run python docs/sync_service_docs.py
uv run zensical build -f docs/zensical.toml --clean --strict
```

## Hosting

### Option A: Docker Compose (Split Infra + Apps Stacks)

Infrastructure (PostgreSQL 18 + RustFS) and application services live in two separate Compose files connected by the shared `eidos-factory` Docker network:

```bash
# 1. Start infrastructure (PostgreSQL 18 + RustFS)
cp deploy/compose/.env.infra.example deploy/compose/.env.infra
# Edit deploy/compose/.env.infra (POSTGRES_PASSWORD, RUSTFS_ACCESS_KEY, RUSTFS_SECRET_KEY)
docker compose --env-file deploy/compose/.env.infra -f deploy/compose/docker-compose.infra.yml up -d

# 2. Start application services (migrate-api-index, migrate-worker-indexer, api-index, svc-embed, worker-indexer, web-console)
cp deploy/compose/.env.apps.example deploy/compose/.env.apps
# Edit deploy/compose/.env.apps (DATABASE_URL, S3_*, ADMIN_API_TOKEN, EMBED_INTERNAL_TOKEN, CONSOLE_SESSION_SECRET >= 32 chars)
docker compose --env-file deploy/compose/.env.apps -f deploy/compose/docker-compose.apps.yml up --build -d

# Or run both together in one command with a combined .env file:
# docker compose --env-file deploy/compose/.env \
#   -f deploy/compose/docker-compose.infra.yml \
#   -f deploy/compose/docker-compose.apps.yml up --build -d
```

Each service also ships its own standalone `apps/<service>/config/.env.example` template and `apps/<service>/scripts/` folder (`migrate.sh` and `makemigrations.sh` for `api-index` and `worker-indexer`). `migrate-api-index` (`/app/apps/api-index/scripts/migrate.sh`) and `migrate-worker-indexer` (`/app/apps/worker-indexer/scripts/migrate.sh`) independently apply each service's autogenerated Alembic migrations against isolated version tables (`alembic_version_api_index`, `alembic_version_worker_indexer`), seed singleton `server_settings`, and ensure the `eidos-snapshots` bucket exists in RustFS (`:9000` S3 API / `:9001` Console). Sign into the Web Console at `http://127.0.0.1:3000/login` using `ADMIN_API_TOKEN`, onboard repositories (single or bulk JSON/YAML), and mint repo-scoped `read` API tokens for developers and CI.

### Option B: Kubernetes (Cloud-Agnostic Kustomize or Helm v3)

```bash
# 1. Create namespace and partitioned least-privilege Secrets (never commit real values)
kubectl apply -f deploy/k8s/base/namespace.yaml
# Populate and apply deploy/k8s/base/secret.example.yaml via External Secrets / sealed-secrets / kubectl

# 2. Deploy with bundled PostgreSQL 18 + RustFS StatefulSet (includes Deployments, HPA, PDB, NetworkPolicies, migrate Jobs, model-seed Job):
kubectl apply -k deploy/k8s/base

# Or deploy against external AWS S3 / Google Cloud Storage / Cloudflare R2 / external RustFS:
kubectl apply -k deploy/k8s/overlays/external-s3

# Or install with the bundled Helm v3 chart (supports Argo CD hooks and VictoriaStack/Grafana observability):
helm upgrade --install eidos-factory deploy/helm/eidos-factory --namespace eidos-factory --create-namespace
```

## Developer Client Usage (`mchawa/eidos`)

Once repositories are indexed, developers configure `eidos/eidos.yaml` and export a repo-scoped read token:

```yaml
version: 1

context:
  index:
    remote_url: https://index.example.com
    repo_id: 42
    token_env: EIDOS_INDEX_REMOTE_TOKEN
    encoding: zstd
    auto_seed: false
  semantic:
    remote_embed_url: null
    remote_embed_docs: false
```

```bash
export EIDOS_INDEX_REMOTE_TOKEN="eidos_rk_..."
```

See the full **[Client Contract & `mchawa/eidos` Integration Guide](docs/src/how-to/client-integration.md)** for the exact snapshot pull (`GET /v1/repos/{repo_id}/index-snapshot`), warm embedding (`POST /v1/embed`), and companion `mchawa/eidos` CLI follow-up contracts (remote semantic sync flags and snapshot pull).

## Documentation & Living Specifications

- Human-facing Diátaxis docs: [`docs/src/index.md`](docs/src/index.md)
- System definition: [`eidos/system.md`](eidos/system.md) (`SYS-EIDOS-FACTORY`)
- Architecture blueprint: [`eidos/architecture/system-architecture.md`](eidos/architecture/system-architecture.md) (`ARCH-EIDOS-FACTORY`)
- Zero-SDK policy: [`eidos/policies/zero-llm-sdks.md`](eidos/policies/zero-llm-sdks.md) (`POL-ZERO-LLM-SDKS`)
- Core domain: [`eidos/domains/remote-indexing/domain.md`](eidos/domains/remote-indexing/domain.md) (`DOM-REMOTE-INDEXING`)
- Contracts: [`CTR-API-INDEX`](eidos/architecture/contracts/api-index.md), [`CTR-SVC-EMBED`](eidos/architecture/contracts/svc-embed.md)

## License

Licensed under the [MIT License](LICENSE).
