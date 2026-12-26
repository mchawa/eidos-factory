---
type: product/system
id: SYS-EIDOS-FACTORY
title: "Eidos Factory: High-Concurrency Software Factory Control Plane"
status: active
archetypes:
  - service
  - cli_tool
  - web_app

decisions:
  - id: DEC-SYS-MONOREPO-APPS-PACKAGES
    title: "Full Service-Split Polyglot Monorepo With Distinct Top-Level Packages and Zero Cross-Service Imports"
    decision: "Organize eidos-factory as a polyglot monorepo with a root uv workspace coordinating packages/factory-core (eidos-factory-core -> factory_core) and deployable apps under apps/{intake,index-service,console-api,worker,console} with distinct top-level Python packages (intake, index_service, console_api, worker), layered src/ structures, zero cross-service imports via factory_core.contracts, colocated per-member tests/ and Diátaxis docs/, and PostgreSQL 18."
    rationale: "Removes PEP 420 eidos_factory namespace indirection, isolates each deployable service's dependencies and container build recipe so peer services never import one another, places tests and Diátaxis docs beside the code they cover, and keeps unified eidos/, docs/, and deploy/ at repo root."
    rejected_alternatives:
      - option: "Keep PEP 420 eidos_factory.* namespace packages and peer service dependencies"
        reason_rejected: "Adds redundant directory nesting under src/ and couples intake, console-api, worker, and index-service build closures together."
      - option: "Split eidos/ into per-app eidos/ directories"
        reason_rejected: "Fragments cross-container contracts, shared invariants, and architectural blast-radius queries across apps that operate on one factory domain."
  - id: DEC-SYS-CONSOLE-REACT-ROUTER-BFF
    title: "Separate Full-Stack React Router v8 Operator Console Backed by Dedicated Console Ops API"
    decision: "Deliver the operator UI as a standalone React Router v8 SSR application (apps/console/, CNT-FACTORY-CONSOLE-WEB) talking over the internal network to a dedicated Python Starlette Console Ops API (apps/console-api/, CNT-FACTORY-CONSOLE-API, serve-console-api on port 8082) rather than embedding a UI into CNT-FACTORY-INTAKE."
    rationale: "Keeps external forge webhook ingress isolated from operator lifecycle mutations, keeps FACTORY_API_TOKEN strictly server-side behind HttpOnly SameSite=Strict session cookies, and reuses Python SQLModel, Ramp Gate, and Temporal orchestration logic without duplication."
    rejected_alternatives:
      - option: "Serve a static SPA from CNT-FACTORY-INTAKE on port 8080"
        reason_rejected: "Couples operator UI deployments to external webhook ingestion and forces Bearer token handling into browser JavaScript."
      - option: "Server-rendered HTMX templates inside Python"
        reason_rejected: "Limits client-side responsiveness for 1,000-row virtualized queues, interactive delta_locks contention graphs, and wave bisection visualizations."
  - id: DEC-SYS-SEPARATE-EXECUTION-PLANE
    title: "Separate Execution Plane From Deterministic Eidos Core"
    decision: "Implement scheduling, sandboxing, contract-hash approval, forge brokering, and optional centralized index snapshot/embedding hosting in the standalone eidos-factory repository, invoking eidos-ai strictly via CLI (--json) and Agent Skills while permitting optional fail-open remote index snapshot seeding and self-hosted deterministic embedding calls between mchawa/eidos clients and CNT-FACTORY-INDEX-SERVICE."
    rationale: "Preserves eidos-ai's zero-AI-call invariant (POL-ZERO-AI-CALL-DEPENDENCY) and keeps living spec governance decoupled from orchestration runtimes, while allowing developers and worker sandboxes to consume read-only derived SQLite index snapshots and deterministic self-hosted embeddings without requiring LLM keys."
    rejected_alternatives:
      - option: "Embed orchestration daemon inside mchawa/eidos"
        reason_rejected: "Couples the deterministic spec engine to LLM runtimes, API keys, and distributed infrastructure."
      - option: "Adopt an open-core software factory platform"
        reason_rejected: "Requires 100% permissive MIT/Apache-2.0 self-hosting without paid RBAC/enterprise tiers."
  - id: DEC-SYS-NO-AI-GATEWAY
    title: "Direct Provider API Keys Without an AI Gateway"
    decision: "Configure worker models and environment-referenced provider API keys directly per role, enforcing rate-limit safety via orchestrator-side semaphores, backoff, and timeouts."
    rationale: "Keeps the self-hosted deployment surface minimal without operating a separate proxy service."
    rejected_alternatives:
      - option: "Deploy LiteLLM or Agent Router proxy"
        reason_rejected: "Explicit non-goal for this project; adds operational components not required for the initial architecture."
  - id: DEC-SYS-ACP-DUAL-HARNESS
    title: "Standardize on ACP-Only Dual Harnesses (Goose v1.64.0 + OpenCode v2.6.7), Standalone Runner Shim, and PG runtime_leases"
    decision: "Retire legacy headless CLI execution universally in favor of ACP JSON-RPC 2.0 over stdio across Goose (Apache-2.0, v1.64.0) and OpenCode (MIT, v2.6.7), sharing self-contained acp.py (stdlib + orjson==3.13.0, zero factory_core imports) copied into Dockerfile.sandbox as /opt/eidos/bin/eidos_acp_runner.py. Enforce deny-by-default built-in and HTTP MCP tool allowlists inside request_permission, coordinate cross-replica provider/agent concurrency via atomic PostgreSQL runtime_leases (sorted global -> provider -> agent advisory locks), and allow dynamic multi-repo serve-worker pods without static --repo mounts."
    rationale: "Unifies local, Docker, and Kubernetes gVisor sandboxes under one enforceable permission protocol, gives operators dual permissive Apache-2.0/MIT harnesses for independent builder/reviewer diversity, enforces live per-agent and per-provider concurrency limits across replicas, and eliminates single-repo pod coupling."
    rejected_alternatives:
      - option: "Keep legacy headless CLI mode alongside ACP"
        reason_rejected: "Cannot intercept individual built-in or HTTP MCP tool calls via deny-by-default request_permission gating."
      - option: "Install factory-core inside Dockerfile.sandbox for K8s ACP runs"
        reason_rejected: "Bloats the untrusted sandbox image with control-plane DB/Temporal/forge code instead of a minimal self-contained stdlib+orjson shim."
      - option: "Allow stdio MCP servers or widen FORBIDDEN_SANDBOX_ENV_SUFFIXES"
        reason_rejected: "Expands sandbox RCE/secret-exfiltration surface; HTTP-only MCPs with declared *_API_KEY secretKeyRef keep strict isolation."
  - id: DEC-SYS-HARNESS-GOOSE
    title: "Select Goose (aaif-goose/goose, Apache-2.0) as Default Coding Agent Harness"
    decision: "Adopt Goose under the Linux Foundation Agentic AI Foundation (AAIF) as the default headless coding harness, executing over ACP JSON-RPC 2.0 stdio behind HarnessAdapter alongside optional OpenCode (MIT, v2.6.7)."
    rationale: "Apache-2.0 license with neutral Linux Foundation governance alongside MCP, lean Rust binary footprint suited to 1,000+ concurrent gVisor pods, native AGENTS.md and .agents/skills/ SKILL.md discovery, and declarative turn/compaction controls."
    rejected_alternatives:
      - option: "OpenCode as default primary harness"
        reason_rejected: "Strong MIT alternative (shipped as secondary ACP adapter), but heavier TypeScript runtime footprint and hosted Console/share surface disabled by default outside neutral foundation governance."
      - option: "Custom raw model API tool loop in control plane"
        reason_rejected: "Duplicates battle-tested diff patching, context compaction, and skills loading while violating POL-ZERO-LLM-SDKS."
  - id: DEC-SYS-ORCHESTRATOR-TEMPORAL
    title: "Select Temporal (MIT) as Durable Workflow Orchestrator"
    decision: "Standardize on temporalio/temporal (MIT) for durable ticket workflows, Option 1 PR approval signals, per-provider task-queue semaphores, exponential backoff retries, and scheduled delta archival."
    rationale: "Battle-tested replay semantics and strong support for 1,000+ concurrent long-lived workflows awaiting human PR approvals and lock acquisition."
    rejected_alternatives:
      - option: "Hatchet as primary orchestrator"
        reason_rejected: "Simpler Postgres-only deployment, but Temporal provides stronger durability and parent/child wave orchestration for the 1,000+ issue target."
  - id: DEC-SYS-TOPOLOGY-SINGLE-REPO
    title: "Target Single-Repo Topology First While Keeping repo_id Scoping"
    decision: "Optimize Phase 2 scheduling and delta_locks around a single target repository while retaining repo_id across all PostgreSQL tables, allocators, and lock APIs."
    rationale: "Keeps initial delivery focused on single-repo conflict serialization and wave selection without blocking future multi-repo expansion."
    rejected_alternatives:
      - option: "Build full multi-repo federation and cross-repo contract DAGs in Phase 2"
        reason_rejected: "Premature complexity before proving single-repo Option 1 throughput."
  - id: DEC-SYS-FORGE-GITHUB-GITLAB
    title: "Support Both GitHub and GitLab Behind ForgeBroker"
    decision: "Ship GitHubForgeBroker (REST v3 + GraphQL ready toggle + X-Hub-Signature-256) and GitLabForgeBroker (REST v4 + X-Gitlab-Token) together under a shared ForgeBroker protocol, deferring internal bare Git."
    rationale: "Covers both major self-hosted and cloud Git forges immediately using permissive httpx REST clients with zero shell git credentials."
    rejected_alternatives:
      - option: "GitHub-only broker in Phase 2"
        reason_rejected: "User requires both GitHub and GitLab support from Phase 2 onward."
  - id: DEC-SYS-HOSTING-COMPOSE-KUSTOMIZE
    title: "Dual Docker Compose and Cloud-Agnostic Kustomize Hosting With Bearer Intake Auth"
    decision: "Ship both Docker Compose (local/single-VPS) and cloud-agnostic Kustomize manifests with a gVisor overlay, bundling self-hosted PostgreSQL and Temporal behind env-var overrides (DATABASE_URL, TEMPORAL_ADDRESS, TEMPORAL_NAMESPACE) and protecting POST /v1/tickets and index endpoints with env-referenced static Bearer auth (FACTORY_API_TOKEN)."
    rationale: "Enables zero-lock-in local onboarding and portable production Kubernetes scaling across k3s, kubeadm, GKE, EKS, and AKS while keeping webhook HMAC/token auth and worker secret isolation intact."
    rejected_alternatives:
      - option: "Kubernetes-only manifests tied to a single cloud provider"
        reason_rejected: "Raises onboarding friction for single-VPS deployments and couples manifests to vendor-specific controllers."
      - option: "Unauthenticated cluster-internal ticket API"
        reason_rejected: "Static Bearer token adds negligible operational overhead while failing closed against lateral pod access."
---
# System: Eidos Factory

## System Vision & Scope

`eidos-factory` is an open-source (MIT), high-concurrency software factory control plane built around [Eidos](https://github.com/mchawa/eidos) living specifications, declarative SpecDeltas (`DLT-*`), and deterministic drift gates. It supports two first-class self-hosted deployment profiles: **Full Software Factory** mode (durable Temporal ticket orchestration, sandboxed coding-agent workers, Option 1 PR approval, wave-bisect merging, and centralized index snapshot/embedding hosting) and standalone **Remote Index Only** mode (`deployment_mode: "index_only"` — zero Temporal, zero coding-agent workers, zero LLM API keys, serving multi-repository read-only SQLite Eidos index snapshots and warm Harrier ONNX embedding calls via `CNT-FACTORY-INDEX-SERVICE` with a full Operator Console UI at `/index`). See [`docs/src/explanation/architecture.md`](../docs/src/explanation/architecture.md) for the full architecture documentation.

## Operating Envelope & Non-Goals

- **Deployment & Trust Boundary**: Self-hosted control plane targeting Docker Compose (local/single-VPS, including standalone `docker-compose.index.yml`) or Kubernetes with gVisor-isolated (`runsc`) singleton worker pods (plus standalone `deploy/k8s/overlays/index-only/`) and PostgreSQL operational state. Agent sandboxes never receive Git push/merge tokens or `FACTORY_API_TOKEN`; optional read-only index snapshot seeding and remote embedding queries authenticate strictly with dedicated `INDEX_READ_TOKEN`.
- **Scale Target**: Single-repo first for full workflow orchestration (keeping `repo_id` for multi-repo expansion), with full multi-repository centralized index snapshot building and warm embedding serving across registered repositories, designed to ramp from single-ticket validation to 1,000+ parallel issues using blast-radius conflict locks, central ID allocation, and batched wave merge queues.
- **Explicit Non-Goals**: No AI gateway proxy (`DEC-SYS-NO-AI-GATEWAY`), no LLM or ML SDK dependencies in the control-plane workspace (`POL-ZERO-LLM-SDKS`), no snapshot upload/writeback from developer laptops or worker sandboxes, no mutable queue state inside Eidos YAML schemas, and no CI-native workflow orchestration at 1,000+ scale.

## Technical Profile

- **Monorepo Layout**: Root `uv` workspace coordinating `packages/factory-core/` (`eidos-factory-core` -> `factory_core`) and deployable services under `apps/{intake,index-service,console-api,worker,console}/` (`intake`, `index_service`, `console_api`, `worker`, `@eidos-factory/console`) with zero cross-service imports, localized per-member `tests/` and Diátaxis `docs/`, co-located `apps/<app>/Dockerfile` recipes, and unified `eidos/`, `docs/`, and `deploy/` at repo root.
- **Languages & Frameworks**: Python 3.14 (`uv`, Typer, Rich, Pydantic v2, `fastyaml-rs`, `orjson`, `alembic`, `sqlalchemy[asyncio]`, `sqlmodel`, `psycopg[binary]`, `httpx`, `temporalio`, `starlette`, `uvicorn`), Node 22 / TypeScript / React Router v8 SSR (`apps/console/`), PostgreSQL 18 as single source of truth (settings including `deployment_mode` and `remote_index_config`, repositories, providers, harnesses, HTTP-only MCPs, versioned agent profiles, allocation rules, and runtime leases) with Alembic migrations over single-source SQL DDL in parity with SQLModel
- **Governance**: Eidos living specifications (`eidos/`), Git-native verification (`eidos validate`, `eidos drift`), and optional read-only centralized index snapshot seeding and deterministic remote Harrier ONNX embedding serving (`CNT-FACTORY-INDEX-SERVICE`)
- **Target Execution Stack**: Temporal (`temporalio`, MIT; omitted in standalone Remote Index Only mode), Docker Compose & cloud-agnostic Kustomize + `agent-sandbox` / gVisor, ACP-only dual harnesses — Goose (`aaif-goose/goose`, Apache-2.0, `v1.64.0`) and OpenCode (`anomalyco/opencode`, MIT, `v2.6.7`) — dynamic multi-repo worker pods, GitHub & GitLab Forge Brokers
