---
type: delta/mutation
id: DLT-2026-012-RESTRUCTURE-REPOSITORY-C0B8
title: "Restructure Repository Into Polyglot Monorepo Under Apps and Packages"
status: applied
vcs:
  branch: feat/operator-console
  base_commit: "cf172deedcd2d242558e9592eb65c89ce9d1ea90"
intent:
  kind: enabler
  motivation: "Adopt a full service-split polyglot monorepo layout under packages/ and apps/ (packages/factory-core + apps/{intake,index-service,console-api,worker,console}) coordinated by a root uv workspace, keeping unified eidos/, docs/, and deploy/ at repo root and co-locating each app's Dockerfile inside apps/<app>/."
mutations:
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Record DEC-SYS-MONOREPO-APPS-PACKAGES and update workspace profile paths from web/ to apps/console/."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-MONOREPO-APPS-PACKAGES"
      body:
        contains:
          - "apps/console/"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Update C4 Level 2 Container Overview source paths to packages/factory-core/ and apps/*."
    expect:
      body:
        contains:
          - "packages/factory-core/src/eidos_factory/db"
          - "apps/intake/src/eidos_factory/intake"
          - "apps/index-service/src/eidos_factory/index_service"
          - "apps/console-api/src/eidos_factory/console_api"
          - "apps/worker/src/eidos_factory/workflows"
          - "apps/console/app"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Relocate CLI container source_path to packages/factory-core/src/eidos_factory/{version.py,cli.py}."
    expect:
      frontmatter:
        source_path:
          - "packages/factory-core/src/eidos_factory/version.py"
          - "packages/factory-core/src/eidos_factory/cli.py"
  - operation: modify
    target: CNT-FACTORY-ADAPTERS
    details: "Relocate adapters container source_path to packages/factory-core/src/eidos_factory/adapters."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/adapters"
  - operation: modify
    target: CNT-FACTORY-RUNNER
    details: "Relocate runner container source_path to packages/factory-core/src/eidos_factory/runner."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/runner"
  - operation: modify
    target: CNT-FACTORY-CONFIG
    details: "Relocate config container source_path to packages/factory-core/src/eidos_factory/config."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/config"
  - operation: modify
    target: CNT-FACTORY-GATEKEEPER
    details: "Relocate gatekeeper container source_path to packages/factory-core/src/eidos_factory/gatekeeper."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/gatekeeper"
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Relocate database container source_path to packages/factory-core/src/eidos_factory/db and update INV-DB-ALEMBIC-MIGRATIONS scope."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/db"
  - operation: modify
    target: INV-DB-ALEMBIC-MIGRATIONS
    details: "Extend stdlib json/yaml/asyncpg zero-import rule wording to cover packages/*/src/eidos_factory/ and apps/*/src/eidos_factory/."
    expect:
      frontmatter:
        rule: "packages/*/src/eidos_factory/"
        test_binding: "tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy"
  - operation: modify
    target: CNT-FACTORY-SCHEDULER
    details: "Relocate scheduler container source_path to packages/factory-core/src/eidos_factory/scheduler."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/scheduler"
  - operation: modify
    target: CNT-FACTORY-FORGE-BROKER
    details: "Relocate forge broker container source_path to packages/factory-core/src/eidos_factory/forge_broker."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/forge_broker"
  - operation: modify
    target: CNT-FACTORY-METRICS
    details: "Relocate metrics container source_path to packages/factory-core/src/eidos_factory/metrics."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/metrics"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Relocate Temporal workflows container source_path to apps/worker/src/eidos_factory/workflows."
    expect:
      frontmatter:
        source_path: "apps/worker/src/eidos_factory/workflows"
  - operation: modify
    target: CNT-FACTORY-INTAKE
    details: "Relocate intake service container source_path to apps/intake/src/eidos_factory/intake."
    expect:
      frontmatter:
        source_path: "apps/intake/src/eidos_factory/intake"
  - operation: modify
    target: CNT-FACTORY-INDEX-SERVICE
    details: "Relocate index service container source_path to apps/index-service/src/eidos_factory/index_service."
    expect:
      frontmatter:
        source_path: "apps/index-service/src/eidos_factory/index_service"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-API
    details: "Relocate console API container source_path to apps/console-api/src/eidos_factory/console_api."
    expect:
      frontmatter:
        source_path: "apps/console-api/src/eidos_factory/console_api"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-WEB
    details: "Relocate React Router console container source_path to apps/console/app and Dockerfile to apps/console/Dockerfile."
    expect:
      frontmatter:
        source_path: "apps/console/app"
      body:
        contains:
          - "apps/console/Dockerfile"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Relocate CLI component source_path to packages/factory-core/src/eidos_factory/cli.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/cli.py"
  - operation: modify
    target: CMP-ADAPTER-PROTOCOL
    details: "Relocate adapter protocol component source_path to packages/factory-core/src/eidos_factory/adapters/base.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/adapters/base.py"
  - operation: modify
    target: CMP-ADAPTER-GOOSE
    details: "Relocate Goose adapter component source_path to packages/factory-core/src/eidos_factory/adapters/goose.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/adapters/goose.py"
  - operation: modify
    target: CMP-RUNNER-LOCAL-DOCKER
    details: "Relocate Docker runner component source_path to packages/factory-core/src/eidos_factory/runner/docker_runner.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/runner/docker_runner.py"
  - operation: modify
    target: CMP-RUNNER-K8S
    details: "Relocate Kubernetes sandbox runner component source_path to packages/factory-core/src/eidos_factory/runner/k8s_runner.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/runner/k8s_runner.py"
  - operation: modify
    target: CMP-FACTORY-CONFIG-SCHEMA
    details: "Relocate config schema component source_path to packages/factory-core/src/eidos_factory/config/schema.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/config/schema.py"
  - operation: modify
    target: CMP-FACTORY-CONFIG-LOADER
    details: "Relocate config loader component source_path to packages/factory-core/src/eidos_factory/config/loader.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/config/loader.py"
  - operation: modify
    target: CMP-GATEKEEPER-CONTRACT-HASH
    details: "Relocate contract hash component source_path to packages/factory-core/src/eidos_factory/gatekeeper/contract_hash.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/gatekeeper/contract_hash.py"
  - operation: modify
    target: CMP-GATEKEEPER-SPEC-APPROVAL
    details: "Relocate spec approval component source_path to packages/factory-core/src/eidos_factory/gatekeeper/spec_approval.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/gatekeeper/spec_approval.py"
  - operation: modify
    target: CMP-GATEKEEPER-PROTECTED-PATHS
    details: "Relocate protected paths component source_path to packages/factory-core/src/eidos_factory/gatekeeper/protected_paths.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/gatekeeper/protected_paths.py"
  - operation: modify
    target: CMP-GATEKEEPER-HOLDOUT
    details: "Relocate holdout component source_path to packages/factory-core/src/eidos_factory/gatekeeper/holdout.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/gatekeeper/holdout.py"
  - operation: modify
    target: CMP-DB-MODELS
    details: "Relocate DB models component source_path to packages/factory-core/src/eidos_factory/db/models.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/db/models.py"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Relocate DB repository component source_path to packages/factory-core/src/eidos_factory/db/repository.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/db/repository.py"
  - operation: modify
    target: CMP-SCHEDULER-SPEC-ALLOCATOR
    details: "Relocate spec allocator component source_path to packages/factory-core/src/eidos_factory/scheduler/spec_allocator.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/scheduler/spec_allocator.py"
  - operation: modify
    target: CMP-SCHEDULER-LOCK-MANAGER
    details: "Relocate lock manager component source_path to packages/factory-core/src/eidos_factory/scheduler/locks.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/scheduler/locks.py"
  - operation: modify
    target: CMP-SCHEDULER-WAVE-COORDINATOR
    details: "Relocate wave coordinator component source_path to packages/factory-core/src/eidos_factory/scheduler/waves.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/scheduler/waves.py"
  - operation: modify
    target: CMP-FORGE-BROKER-PROTOCOL
    details: "Relocate forge broker protocol component source_path to packages/factory-core/src/eidos_factory/forge_broker/base.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/forge_broker/base.py"
  - operation: modify
    target: CMP-FORGE-BROKER-GITHUB
    details: "Relocate GitHub broker component source_path to packages/factory-core/src/eidos_factory/forge_broker/github.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/forge_broker/github.py"
  - operation: modify
    target: CMP-FORGE-BROKER-GITLAB
    details: "Relocate GitLab broker component source_path to packages/factory-core/src/eidos_factory/forge_broker/gitlab.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/forge_broker/gitlab.py"
  - operation: modify
    target: CMP-METRICS-RAMP-GATE
    details: "Relocate metrics ramp gate component source_path to packages/factory-core/src/eidos_factory/metrics/ramp.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/eidos_factory/metrics/ramp.py"
  - operation: modify
    target: CMP-WORKFLOW-SINGLE-PR
    details: "Relocate single-PR workflow component source_path to apps/worker/src/eidos_factory/workflows/single_pr.py."
    expect:
      frontmatter:
        source_path: "apps/worker/src/eidos_factory/workflows/single_pr.py"
  - operation: modify
    target: CMP-WORKFLOW-ARCHIVE
    details: "Relocate archive workflow component source_path to apps/worker/src/eidos_factory/workflows/archive.py."
    expect:
      frontmatter:
        source_path: "apps/worker/src/eidos_factory/workflows/archive.py"
  - operation: modify
    target: CMP-WORKFLOW-STAGE-EXECUTOR
    details: "Relocate stage executor component source_path to apps/worker/src/eidos_factory/workflows/executor.py."
    expect:
      frontmatter:
        source_path: "apps/worker/src/eidos_factory/workflows/executor.py"
  - operation: modify
    target: CMP-WORKFLOW-WORKER
    details: "Relocate Temporal worker component source_path to apps/worker/src/eidos_factory/workflows/worker.py."
    expect:
      frontmatter:
        source_path: "apps/worker/src/eidos_factory/workflows/worker.py"
  - operation: modify
    target: CMP-INTAKE-HTTP-APP
    details: "Relocate intake ASGI component source_path to apps/intake/src/eidos_factory/intake/app.py."
    expect:
      frontmatter:
        source_path: "apps/intake/src/eidos_factory/intake/app.py"
  - operation: modify
    target: CMP-INDEX-SERVICE-CLIENT
    details: "Relocate index service component source_path to apps/index-service/src/eidos_factory/index_service/service.py."
    expect:
      frontmatter:
        source_path: "apps/index-service/src/eidos_factory/index_service/service.py"
  - operation: modify
    target: CMP-CONSOLE-API-APP
    details: "Relocate console API component source_path to apps/console-api/src/eidos_factory/console_api/app.py."
    expect:
      frontmatter:
        source_path: "apps/console-api/src/eidos_factory/console_api/app.py"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Relocate CLI contract specification_file to packages/factory-core/src/eidos_factory/cli.py."
    expect:
      frontmatter:
        specification_file: "packages/factory-core/src/eidos_factory/cli.py"
  - operation: modify
    target: CTR-FACTORY-INTAKE-API
    details: "Relocate intake OpenAPI specification_file to apps/intake/src/eidos_factory/intake/openapi.yaml."
    expect:
      frontmatter:
        specification_file: "apps/intake/src/eidos_factory/intake/openapi.yaml"
  - operation: modify
    target: CTR-FACTORY-CONSOLE-API
    details: "Relocate console API OpenAPI specification_file to apps/console-api/src/eidos_factory/console_api/openapi.yaml."
    expect:
      frontmatter:
        specification_file: "apps/console-api/src/eidos_factory/console_api/openapi.yaml"
  - operation: modify
    target: CAP-OPERATOR-CONSOLE
    details: "Update INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE test_binding path from web/tests/ to apps/console/tests/."
    expect:
      frontmatter:
        technical.invariants.id:
          - "INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE"
  - operation: modify
    target: INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE
    details: "Bind INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE to apps/console/tests/session.server.test.ts::test_session_cookie_security_and_no_token_exposure."
    expect:
      frontmatter:
        test_binding: "apps/console/tests/session.server.test.ts::test_session_cookie_security_and_no_token_exposure"
  - operation: modify
    target: CLT-FACTORY-CONSOLE
    details: "Update client specification workspace path references from web/ to apps/console/."
    expect:
      body:
        contains:
          - "apps/console/"
  - operation: modify
    target: DS-FACTORY-CONSOLE
    details: "Update design system styles directory reference from web/app/styles/ to apps/console/app/styles/."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-DS-VANILLA-CSS-TOKENS"
---
# SpecDelta: Restructure Repository Into Polyglot Monorepo Under Apps and Packages

## Problem Statement
`eidos-factory` currently mixes all Python services (`intake`, `index-service`, `console-api`, `workflows`) and shared libraries inside a single top-level `src/eidos_factory/` package, places the React Router console at `web/`, and centralizes Dockerfiles under `docker/`. Splitting deployable services and the web console into `apps/` with shared Python primitives under `packages/factory-core/` creates clear deployment boundaries, per-app Dockerfiles, and lean workspace-scoped container installs while preserving the unified `eidos_factory.*` import namespace and single `eidos-factory` CLI.

## Proposed Specification Changes
- Record `DEC-SYS-MONOREPO-APPS-PACKAGES` on `SYS-EIDOS-FACTORY` defining the root `uv` workspace + `apps/console` (`pnpm`) monorepo topology with unified `eidos/`, `docs/`, and `deploy/` at root and co-located `apps/<app>/Dockerfile` files.
- Relocate shared core Python containers/components to `packages/factory-core/src/eidos_factory/` using a PEP 420 implicit namespace package (replacing `src/eidos_factory/__init__.py` with `packages/factory-core/src/eidos_factory/version.py`).
- Relocate deployable service apps to `apps/intake/`, `apps/index-service/`, `apps/console-api/`, `apps/worker/`, and `apps/console/`, each owning its `Dockerfile` and package manifest.
- Update all `source_path`, `specification_file`, `test_binding`, `eidos/eidos.yaml`, and team memory anchors to the new monorepo paths.

## Implementation Plan
1. **SpecDelta & Living Spec Co-Evolution**: Author `DLT-2026-009` and update `eidos/system.md`, `eidos/architecture/system-architecture.md`, all 14 `CNT-*`, all 26 `CMP-*`, all 3 `CTR-*`, `CAP-OPERATOR-CONSOLE`, `CLT-FACTORY-CONSOLE`, `DS-FACTORY-CONSOLE`, `eidos/eidos.yaml`, and `eidos/memory/*`.
2. **Root `uv` Workspace & Package/App Restructuring**:
   - Move shared Python subpackages (`adapters`, `config`, `db`, `forge_broker`, `gatekeeper`, `metrics`, `runner`, `scheduler`, `cli.py`, `version.py`) into `packages/factory-core/src/eidos_factory/` with `packages/factory-core/pyproject.toml` (`eidos-factory-core`); make `cli.py` lazily import `uvicorn`, `temporalio.client`, `intake`, and `index_service` so `factory-core` has zero circular dependencies on `apps/*`.
   - Move `intake`, `index_service`, `console_api`, and `workflows` into `apps/intake/`, `apps/index-service/`, `apps/console-api/`, and `apps/worker/`, each with its own `pyproject.toml` and `Dockerfile` (plus `apps/worker/Dockerfile.sandbox` preserving the isolated Goose sandbox image).
   - Move `web/` to `apps/console/` with `apps/console/Dockerfile` and retire root `docker/` and `src/`.
   - Configure root `pyproject.toml` as a `[tool.uv.workspace]` virtual root (`package = false`) pulling all 5 Python workspace members, regenerate `uv.lock`, and update `alembic.ini`, `.gitignore`, `.dockerignore`, and `prek.toml`.
3. **Manifests, CI, Tests & Documentation**:
   - Update `deploy/compose/docker-compose.yml`, `deploy/k8s/base/{intake,index-service,console-api,console}.yaml`, `.github/workflows/ci.yml`, `tests/{test_cli,test_migrations,test_policy_zero_llm_sdks,test_deploy_manifests,test_executor,test_console_api}.py`, `README.md`, `apps/console/README.md`, and `docs/src/**`.
   - Strengthen `INV-POL-ZERO-LLM-SDKS` and `INV-DB-ALEMBIC-MIGRATIONS` tests to scan every workspace `pyproject.toml`, `apps/console/package.json`, and every `*.py` under `packages/*/src/` and `apps/*/src/`.
4. **Verification, Review & Delta Apply**: Run `uv sync --locked`, `ruff`, `ty`, `pytest --cov` (`>= 90%`), `apps/console` `pnpm run typecheck && test && build`, `zensical build --strict`, `eidos delta verify`, independent adversarial diff review, `eidos delta apply DLT-2026-009`, and post-apply `eidos drift --uncommitted --json`.

## Non-Goals
- No renaming of the Python import namespace (`eidos_factory.*`) or CLI subcommand names (`eidos-factory serve-*`).
- No split of `eidos/` into per-app spec directories (remains a single unified spec graph at repo root).
- No functional changes to runtime workflows, HTTP APIs, or console UI screens.
