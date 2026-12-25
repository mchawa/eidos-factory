# eidos-factory

Open-source (MIT) high-concurrency software factory control plane built around [Eidos](https://github.com/mchawa/eidos) living specifications, declarative SpecDeltas (`DLT-*`), and deterministic drift gates.

This repository is itself governed by Eidos under [`eidos/`](eidos/) and follows the same Python / `uv` / `ruff` / `ty` / `pytest` / `prek` conventions as `mchawa/eidos`.

> **Status:** Phase 1 local slice complete (`goose` adapter, local Docker runner, protected-path gate) — see [`docs/design.md`](docs/design.md) for the full architecture and rollout roadmap.

## Core Principles

- **100% open source (MIT / Apache-2.0)** — no open-core SaaS control planes or vendor lock-in.
- **Zero modifications to `eidos-ai` core** — Eidos stays a deterministic, zero-AI CLI substrate (`DEC-SYS-ZERO-AI-SUBSTRATE` / `POL-ZERO-AI-CALL-DEPENDENCY`).
- **Zero LLM SDKs in the control plane** — enforced by `POL-ZERO-LLM-SDKS` (`INV-POL-ZERO-LLM-SDKS`); models run in spawned headless `goose` (`aaif-goose/goose`, Apache-2.0) workers with env-referenced API keys.
- **Single-PR Spec Approval (Option 1)** — Draft PR with `DLT-*` spec (`status: in_review`) → human approval bound to canonical SHA-256 hash of `mutations` + `expect` → Stage 2 code + `status: applied` pushed to the same PR → verify, review, and merge.
- **Designed for 1,000+ parallel issues** — durable workflow orchestration, gVisor-isolated Kubernetes sandboxes, central PostgreSQL queue & blast-radius locks, brokered Git writes, and batched wave merge queues.

## Repository Layout

```text
eidos-factory/
├── docs/design.md              # Architecture & rollout blueprint
├── eidos/                      # Living specifications, SpecDeltas, policies & eidos.yaml
├── src/eidos_factory/
│   ├── cli.py                  # Typer CLI (info, config validate/show, run)
│   ├── config/                 # Open Factory Spec v0.1 + x-eidos Pydantic schema & loader
│   ├── adapters/               # HarnessAdapter protocol & GooseAdapter (CLI JSON + ACP stdio)
│   ├── runner/                 # LocalDockerRunner (isolated clones, -e KEY only, patch.diff)
│   ├── gatekeeper/             # Canonical contract hashing & protected-path verifier
│   ├── db/migrations/          # Draft PostgreSQL DDL (001_initial_schema.sql)
│   ├── intake/                 # Planned (Phase 2)
│   ├── index_service/          # Planned (Phase 3)
│   ├── scheduler/              # Planned (Phase 2)
│   ├── workflows/              # Planned (Phase 3)
│   └── forge_broker/           # Planned (Phase 2)
├── workers/                    # Role prompts (triage, planner, builder, researcher, reviewer)
├── runners/                    # Open Factory Spec runner definitions
├── docker/                     # Non-root worker Dockerfile with uv, eidos-ai, and goose
├── deploy/k8s/                 # Planned Kubernetes manifests (Phase 3)
├── factory.yaml                # Repository-native Open Factory Spec v0.1 + x-eidos config
├── prek.toml                   # Pre-commit hook configuration
└── tests/                      # Unit, subprocess, and invariant-bound tests (>=90% coverage)
```

## Quickstart

```bash
# Install dependencies and dev tooling
uv sync

# Validate the repository's factory.yaml and inspect CLI metadata
uv run eidos-factory info
uv run eidos-factory config validate factory.yaml

# Run lint, format check, type check, and tests with coverage
uv run ruff check src tests
uv run ruff format --check src tests
uv run ty check
uv run pytest --cov --cov-report=term-missing

# Verify Eidos living specs and drift governance
uvx --from eidos-ai eidos index sync
uvx --from eidos-ai eidos validate eidos
uvx --from eidos-ai eidos drift --uncommitted
```

## Living Specifications (`eidos/`)

- System definition: [`eidos/system.md`](eidos/system.md) (`SYS-EIDOS-FACTORY`)
- Architecture blueprint: [`eidos/architecture/system-architecture.md`](eidos/architecture/system-architecture.md) (`ARCH-EIDOS-FACTORY`)
- Policies: [`POL-ZERO-LLM-SDKS`](eidos/policies/zero-llm-sdks.md)
- Domains: [`DOM-ORCHESTRATION`](eidos/domains/orchestration/domain.md), [`DOM-GOVERNANCE`](eidos/domains/governance/domain.md)
- Containers: [`CNT-FACTORY-CLI`](eidos/architecture/containers/factory-cli.md), [`CNT-FACTORY-CONFIG`](eidos/architecture/containers/factory-config.md), [`CNT-FACTORY-GATEKEEPER`](eidos/architecture/containers/factory-gatekeeper.md), [`CNT-FACTORY-DB`](eidos/architecture/containers/factory-db.md), [`CNT-FACTORY-CONTROL-PLANE`](eidos/architecture/containers/factory-control-plane.md)
- Contracts: [`CTR-FACTORY-CLI`](eidos/architecture/contracts/factory-cli.md)

## License

Licensed under the [MIT License](LICENSE).
