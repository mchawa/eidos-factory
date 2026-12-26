---
type: delta/mutation
id: DLT-2026-018-DROP-EIDOS-8EE8
title: "Drop eidos_factory Namespace, Decouple Services, Localize Tests and Diataxis Docs, and Upgrade to PostgreSQL 18"
status: applied
intent:
  kind: enabler
  motivation: "Remove the PEP 420 eidos_factory namespace wrapper across Python workspace members in favor of distinct top-level packages (factory_core, intake, index_service, console_api, worker) with consistent layered src/ layouts, eliminate all cross-service imports via shared factory_core.contracts DTOs, colocate tests and Diátaxis docs inside each service/package (linked into the main Zensical site), and upgrade PostgreSQL from 16 to 18 (including the PG 18 /var/lib/postgresql volume layout)."
vcs:
  branch: main
  base_commit: "1d53bf6d1ea20c01b69d340abf03c49fc8477188"
mutations:
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Update DEC-SYS-MONOREPO-APPS-PACKAGES to drop the eidos_factory namespace wrapper, adopt distinct top-level packages with zero cross-service imports, colocate per-member tests and Diátaxis docs, and run PostgreSQL 18."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-MONOREPO-APPS-PACKAGES"
      body:
        contains:
          - "factory_core"
          - "PostgreSQL 18"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Update C4 container source_path mappings to src/{factory_core,intake,index_service,console_api,worker}, register CNT-FACTORY-CONTRACTS, and document the zero cross-service import rule."
    expect:
      body:
        contains:
          - "CNT-FACTORY-CONTRACTS"
          - "packages/factory-core/src/factory_core"
  - operation: add
    target: CNT-FACTORY-CONTRACTS
    details: "Add shared contracts container in packages/factory-core/src/factory_core/contracts holding Temporal workflow DTOs, names, queue helpers, and IndexBlastRadiusProtocol so peer services never import one another."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/contracts"
        tier: "core"
      body:
        contains:
          - "TicketWorkflowInput"
          - "SINGLE_PR_WORKFLOW_NAME"
  - operation: add
    target: CMP-CORE-CONTRACTS
    details: "Add cross-service Temporal & index contracts component in packages/factory-core/src/factory_core/contracts/{workflows,index}.py (temporalio-free, keeping build_retry_policy inside worker)."
    expect:
      frontmatter:
        container: "CNT-FACTORY-CONTRACTS"
        source_path:
          - "packages/factory-core/src/factory_core/contracts/workflows.py"
          - "packages/factory-core/src/factory_core/contracts/index.py"
      body:
        contains:
          - "IndexBlastRadiusProtocol"
          - "IndexServiceError"
          - "provider_task_queue"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Relocate source_path to packages/factory-core/src/factory_core/{version,cli}.py."
    expect:
      frontmatter:
        source_path:
          - "packages/factory-core/src/factory_core/version.py"
          - "packages/factory-core/src/factory_core/cli.py"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Relocate source_path to packages/factory-core/src/factory_core/cli.py and import direct top-level packages."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/cli.py"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.11.0 updating specification_file to packages/factory-core/src/factory_core/cli.py (subsequently bumped to 0.12.0 by DLT-2026-019-WIRE-HTTP-31AC)."
    expect:
      frontmatter:
        specification_file: "packages/factory-core/src/factory_core/cli.py"
  - operation: modify
    target: CNT-FACTORY-ADAPTERS
    details: "Relocate source_path to packages/factory-core/src/factory_core/adapters."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/adapters"
  - operation: modify
    target: CMP-ADAPTER-PROTOCOL
    details: "Relocate source_path to packages/factory-core/src/factory_core/adapters/base.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/adapters/base.py"
  - operation: modify
    target: CMP-ADAPTER-GOOSE
    details: "Relocate source_path to packages/factory-core/src/factory_core/adapters/goose.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/adapters/goose.py"
  - operation: modify
    target: CNT-FACTORY-CONFIG
    details: "Relocate source_path to packages/factory-core/src/factory_core/config."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/config"
  - operation: modify
    target: CMP-FACTORY-CONFIG-SCHEMA
    details: "Relocate source_path to packages/factory-core/src/factory_core/config/schema.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/config/schema.py"
  - operation: modify
    target: CMP-FACTORY-CONFIG-LOADER
    details: "Relocate source_path to packages/factory-core/src/factory_core/config/loader.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/config/loader.py"
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Relocate source_path to packages/factory-core/src/factory_core/db and update INV-DB-ALEMBIC-MIGRATIONS test_binding to packages/factory-core/tests/test_migrations.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/db"
        invariants.id:
          - "INV-DB-ALEMBIC-MIGRATIONS"
  - operation: modify
    target: INV-DB-ALEMBIC-MIGRATIONS
    details: "Update INV-DB-ALEMBIC-MIGRATIONS rule and test_binding to packages/factory-core/tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy scanning packages/*/src/ and apps/*/src/."
    expect:
      frontmatter:
        rule: "packages/*/src/"
        test_binding: "packages/factory-core/tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy"
  - operation: modify
    target: CMP-DB-MODELS
    details: "Relocate source_path to packages/factory-core/src/factory_core/db/models.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/db/models.py"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Relocate source_path to packages/factory-core/src/factory_core/db/{types,memory_store,postgres_store,repository}.py."
    expect:
      frontmatter:
        source_path:
          - "packages/factory-core/src/factory_core/db/types.py"
          - "packages/factory-core/src/factory_core/db/memory_store.py"
          - "packages/factory-core/src/factory_core/db/postgres_store.py"
          - "packages/factory-core/src/factory_core/db/repository.py"
  - operation: modify
    target: CNT-FACTORY-FORGE-BROKER
    details: "Relocate source_path to packages/factory-core/src/factory_core/forge_broker."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/forge_broker"
  - operation: modify
    target: CMP-FORGE-BROKER-PROTOCOL
    details: "Relocate source_path to packages/factory-core/src/factory_core/forge_broker/base.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/forge_broker/base.py"
  - operation: modify
    target: CMP-FORGE-BROKER-GITHUB
    details: "Relocate source_path to packages/factory-core/src/factory_core/forge_broker/github.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/forge_broker/github.py"
  - operation: modify
    target: CMP-FORGE-BROKER-GITLAB
    details: "Relocate source_path to packages/factory-core/src/factory_core/forge_broker/gitlab.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/forge_broker/gitlab.py"
  - operation: modify
    target: CNT-FACTORY-GATEKEEPER
    details: "Relocate source_path to packages/factory-core/src/factory_core/gatekeeper."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/gatekeeper"
  - operation: modify
    target: CMP-GATEKEEPER-CONTRACT-HASH
    details: "Relocate source_path to packages/factory-core/src/factory_core/gatekeeper/contract_hash.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/gatekeeper/contract_hash.py"
  - operation: modify
    target: CMP-GATEKEEPER-HOLDOUT
    details: "Relocate source_path to packages/factory-core/src/factory_core/gatekeeper/holdout.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/gatekeeper/holdout.py"
  - operation: modify
    target: CMP-GATEKEEPER-PROTECTED-PATHS
    details: "Relocate source_path to packages/factory-core/src/factory_core/gatekeeper/protected_paths.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/gatekeeper/protected_paths.py"
  - operation: modify
    target: CMP-GATEKEEPER-SPEC-APPROVAL
    details: "Relocate source_path to packages/factory-core/src/factory_core/gatekeeper/spec_approval.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/gatekeeper/spec_approval.py"
  - operation: modify
    target: CNT-FACTORY-METRICS
    details: "Relocate source_path to packages/factory-core/src/factory_core/metrics."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/metrics"
  - operation: modify
    target: CMP-METRICS-RAMP-GATE
    details: "Relocate source_path to packages/factory-core/src/factory_core/metrics/ramp.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/metrics/ramp.py"
  - operation: modify
    target: CNT-FACTORY-RUNNER
    details: "Relocate source_path to packages/factory-core/src/factory_core/runner."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/runner"
  - operation: modify
    target: CMP-RUNNER-LOCAL-DOCKER
    details: "Relocate source_path to packages/factory-core/src/factory_core/runner/docker_runner.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/runner/docker_runner.py"
  - operation: modify
    target: CMP-RUNNER-K8S
    details: "Relocate source_path to packages/factory-core/src/factory_core/runner/k8s_runner.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/runner/k8s_runner.py"
  - operation: modify
    target: CNT-FACTORY-SCHEDULER
    details: "Relocate source_path to packages/factory-core/src/factory_core/scheduler."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/scheduler"
  - operation: modify
    target: CMP-SCHEDULER-LOCK-MANAGER
    details: "Relocate source_path to packages/factory-core/src/factory_core/scheduler/locks.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/scheduler/locks.py"
  - operation: modify
    target: CMP-SCHEDULER-SPEC-ALLOCATOR
    details: "Relocate source_path to packages/factory-core/src/factory_core/scheduler/spec_allocator.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/scheduler/spec_allocator.py"
  - operation: modify
    target: CMP-SCHEDULER-WAVE-COORDINATOR
    details: "Relocate source_path to packages/factory-core/src/factory_core/scheduler/waves.py."
    expect:
      frontmatter:
        source_path: "packages/factory-core/src/factory_core/scheduler/waves.py"
  - operation: modify
    target: CNT-FACTORY-INTAKE
    details: "Relocate source_path to apps/intake/src/intake with layered api/ and services/ structure and zero dependency on eidos-factory-worker."
    expect:
      frontmatter:
        source_path: "apps/intake/src/intake"
  - operation: modify
    target: CMP-INTAKE-HTTP-APP
    details: "Relocate intake into apps/intake/src/intake/api/app.py and apps/intake/src/intake/services/dispatcher.py consuming factory_core.contracts."
    expect:
      frontmatter:
        source_path:
          - "apps/intake/src/intake/api/app.py"
          - "apps/intake/src/intake/services/dispatcher.py"
  - operation: modify
    target: CTR-FACTORY-INTAKE-API
    details: "Bump CTR-FACTORY-INTAKE-API to 0.4.1 updating specification_file to apps/intake/src/intake/api/openapi.yaml."
    expect:
      frontmatter:
        version: "0.4.1"
        specification_file: "apps/intake/src/intake/api/openapi.yaml"
  - operation: modify
    target: CNT-FACTORY-INDEX-SERVICE
    details: "Relocate source_path to apps/index-service/src/index_service with layered api/ and services/ structure."
    expect:
      frontmatter:
        source_path: "apps/index-service/src/index_service"
  - operation: modify
    target: CMP-INDEX-SERVICE-CLIENT
    details: "Relocate index-service into apps/index-service/src/index_service/api/app.py and apps/index-service/src/index_service/services/service.py."
    expect:
      frontmatter:
        source_path:
          - "apps/index-service/src/index_service/api/app.py"
          - "apps/index-service/src/index_service/services/service.py"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-API
    details: "Relocate source_path to apps/console-api/src/console_api with layered api/ and services/ structure and zero dependencies on worker or index-service."
    expect:
      frontmatter:
        source_path: "apps/console-api/src/console_api"
  - operation: modify
    target: CMP-CONSOLE-API-APP
    details: "Relocate console-api into apps/console-api/src/console_api/api/{app,serializers}.py and apps/console-api/src/console_api/services/{clients,events}.py."
    expect:
      frontmatter:
        source_path:
          - "apps/console-api/src/console_api/api/app.py"
          - "apps/console-api/src/console_api/api/serializers.py"
          - "apps/console-api/src/console_api/services/clients.py"
          - "apps/console-api/src/console_api/services/events.py"
  - operation: modify
    target: CTR-FACTORY-CONSOLE-API
    details: "Bump CTR-FACTORY-CONSOLE-API to 0.2.1 updating specification_file to apps/console-api/src/console_api/api/openapi.yaml."
    expect:
      frontmatter:
        version: "0.2.1"
        specification_file: "apps/console-api/src/console_api/api/openapi.yaml"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Relocate source_path to apps/worker/src/worker with layered workflows/, activities/, and services/ structure and zero dependency on index-service."
    expect:
      frontmatter:
        source_path: "apps/worker/src/worker"
  - operation: modify
    target: CMP-WORKFLOW-SINGLE-PR
    details: "Relocate source_path to apps/worker/src/worker/workflows/single_pr.py re-exporting shared DTOs from factory_core.contracts."
    expect:
      frontmatter:
        source_path: "apps/worker/src/worker/workflows/single_pr.py"
  - operation: modify
    target: CMP-WORKFLOW-ARCHIVE
    details: "Relocate source_path to apps/worker/src/worker/workflows/archive.py."
    expect:
      frontmatter:
        source_path: "apps/worker/src/worker/workflows/archive.py"
  - operation: modify
    target: CMP-WORKFLOW-WAVE-MERGE
    details: "Relocate source_path to apps/worker/src/worker/workflows/wave_merge.py and apps/worker/src/worker/services/wave_driver.py."
    expect:
      frontmatter:
        source_path:
          - "apps/worker/src/worker/workflows/wave_merge.py"
          - "apps/worker/src/worker/services/wave_driver.py"
  - operation: modify
    target: CMP-WORKFLOW-STAGE-EXECUTOR
    details: "Relocate source_path to apps/worker/src/worker/services/{artifacts,sandboxes,executor}.py."
    expect:
      frontmatter:
        source_path:
          - "apps/worker/src/worker/services/artifacts.py"
          - "apps/worker/src/worker/services/sandboxes.py"
          - "apps/worker/src/worker/services/executor.py"
  - operation: modify
    target: CMP-WORKFLOW-WORKER
    details: "Relocate source_path to apps/worker/src/worker/activities/worker.py."
    expect:
      frontmatter:
        source_path: "apps/worker/src/worker/activities/worker.py"
  - operation: modify
    target: CAP-CONFIG-VALIDATION
    details: "Update test_binding paths to packages/factory-core/tests/."
    expect:
      frontmatter:
        technical.invariants.test_binding:
          - "packages/factory-core/tests/test_config.py::test_duplicate_yaml_keys_rejected"
  - operation: modify
    target: CAP-SANDBOXED-EXECUTION
    details: "Update test_binding paths to packages/factory-core/tests/."
    expect:
      frontmatter:
        technical.invariants.test_binding:
          - "packages/factory-core/tests/test_goose_adapter.py::test_build_env_forwards_only_allowed_secret"
  - operation: modify
    target: CAP-SINGLE-PR-APPROVAL
    details: "Update test_binding path to packages/factory-core/tests/."
    expect:
      frontmatter:
        technical.invariants.test_binding:
          - "packages/factory-core/tests/test_contract_hash.py::test_contract_hash_ignores_status_and_vcs_and_detects_tampering"
  - operation: modify
    target: CAP-CONCURRENCY-RAMP
    details: "Update test_binding paths to packages/factory-core/tests/ and apps/worker/tests/."
    expect:
      frontmatter:
        technical.invariants.test_binding:
          - "apps/worker/tests/test_executor.py::test_stage_executor_lifecycle_and_tamper_rejection"
  - operation: modify
    target: CAP-ORCHESTRATION-AND-BROKERING
    details: "Update test_binding paths to packages/factory-core/tests/ and apps/worker/tests/."
    expect:
      frontmatter:
        technical.invariants.test_binding:
          - "apps/worker/tests/test_workflows.py::test_planned_single_pr_workflow_and_lock_release_invariant"
  - operation: modify
    target: CAP-HOSTED-FACTORY-RUNTIME
    details: "Bump CAP-HOSTED-FACTORY-RUNTIME to 0.3.0, update test_binding paths to apps/{intake,index-service,worker}/tests/ and packages/factory-core/tests/, and add INV-ARCH-NO-CROSS-SERVICE-IMPORTS."
    expect:
      frontmatter:
        version: "0.3.0"
        technical.containers:
          - "CNT-FACTORY-CONTRACTS"
        technical.invariants.id:
          - "INV-ARCH-NO-CROSS-SERVICE-IMPORTS"
  - operation: add
    target: INV-ARCH-NO-CROSS-SERVICE-IMPORTS
    details: "Enforce zero cross-service Python imports and zero peer-service pyproject.toml dependencies among apps/{intake,index-service,console-api,worker}."
    expect:
      frontmatter:
        rule: "import"
        test_binding: "tests/test_no_cross_service_imports.py::test_no_cross_service_imports_or_peer_dependencies"
  - operation: modify
    target: CAP-OPERATOR-CONSOLE
    details: "Bump CAP-OPERATOR-CONSOLE to 0.2.1, update Console API test_binding paths to apps/console-api/tests/test_console_api.py, and bind INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE to root tests/test_cross_service_breaker.py."
    expect:
      frontmatter:
        version: "0.2.1"
        technical.invariants.test_binding:
          - "apps/console-api/tests/test_console_api.py::test_console_api_auth_fail_closed"
          - "tests/test_cross_service_breaker.py::test_circuit_breaker_persisted_and_enforced_across_services"
  - operation: modify
    target: INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE
    details: "Move cross-service breaker test (console_api + intake + worker) to root tests/test_cross_service_breaker.py so apps/console-api/tests runs in isolation."
    expect:
      frontmatter:
        test_binding: "tests/test_cross_service_breaker.py::test_circuit_breaker_persisted_and_enforced_across_services"
tombstone:
  search_tokens:
    - "src/eidos_factory"
    - "eidos_factory."
    - "postgres:16-alpine"
    - "PostgreSQL 16"
  allowed_reasons:
    - path: "eidos/system.md"
      reason: "Rejected alternative rationale referencing retired PEP 420 eidos_factory.* namespace."
    - path: "docs/src/how-to/deploy-compose.md"
      reason: "PostgreSQL 16 -> 18 volume upgrade guide."
    - path: "docs/src/how-to/deploy-kubernetes.md"
      reason: "PostgreSQL 16 -> 18 PVC upgrade guide."
    - path: "eidos/deltas/dlt-2026-014-centralize-repo-5532.md"
      reason: "Untracked proposed delta from another session; flagged for refresh before apply."
    - path: "eidos/deltas/dlt-2026-016-add-keycloak-1422.md"
      reason: "Untracked proposed delta from another session; flagged for refresh before apply."
    - path: "eidos/deltas/dlt-2026-017-add-recurring-3883.md"
      reason: "Untracked proposed delta from another session; flagged for refresh before apply."
    - path: "eidos/deltas/dlt-2026-018-drop-eidos-8ee8.md"
      reason: "Self-reference inside tombstone policy."
---
# SpecDelta: Drop `eidos_factory` Namespace, Decouple Services, Localize Tests and Diátaxis Docs, and Upgrade to PostgreSQL 18

## Problem Statement
1. Nesting every Python workspace member under `src/eidos_factory/` adds unnecessary directory indirection (PEP 420 namespace package) and obscures service boundaries.
2. Services currently couple directly to one another: `apps/intake` and `apps/console-api` depend on `eidos-factory-worker`, `apps/console-api` optionally imports `eidos_factory.index_service`, and `apps/worker/pyproject.toml` declares an unused `eidos-factory-index-service` dependency.
3. All Python tests live centrally in root `tests/` instead of alongside each service/package (unlike `apps/console/tests/`).
4. Per-service and per-package Diátaxis documentation does not exist yet.
5. Runtime manifests, CI, tests, and docs still pin PostgreSQL 16 (`postgres:16-alpine`).

## Proposed Specification Changes
1. **Drop `eidos_factory` & standardize layered `src/` layout**:
   - `packages/factory-core/src/factory_core/` (`adapters`, `config`, `contracts`, `db`, `forge_broker`, `gatekeeper`, `metrics`, `runner`, `scheduler`, `cli.py`, `version.py`).
   - `apps/intake/src/intake/{__init__,__main__}.py`, `api/{app.py,openapi.yaml}`, `services/dispatcher.py`.
   - `apps/index-service/src/index_service/{__init__,__main__}.py`, `api/app.py`, `services/service.py`.
   - `apps/console-api/src/console_api/{__init__,__main__}.py`, `api/{app.py,serializers.py,openapi.yaml}`, `services/{clients.py,events.py}`.
   - `apps/worker/src/worker/{__init__,__main__}.py`, `workflows/{archive,single_pr,wave_merge}.py` (sandbox-safe only), `activities/worker.py`, `services/{artifacts,sandboxes,executor,wave_driver}.py`.
2. **Eliminate cross-service imports (`CNT-FACTORY-CONTRACTS`, `CMP-CORE-CONTRACTS`, `INV-ARCH-NO-CROSS-SERVICE-IMPORTS`)**:
   - Move shared **temporalio-free** Temporal DTOs/names/helpers (`WorkflowMode`, `WorkflowStatus`, `TicketWorkflowInput`, `SpecApprovalSignal`, `TicketWorkflowResult`, `DeltaArchiveInput`, `DeltaArchiveResult`, `WaveMergeState`, `WaveMergeInput`, `WaveCandidateSelection`, `WaveMergeOutcome`, `provider_task_queue`, `SINGLE_PR_WORKFLOW_NAME`, `DELTA_ARCHIVE_WORKFLOW_NAME`, `WAVE_MERGE_WORKFLOW_NAME`, `APPROVE_SPEC_SIGNAL_NAME`) into `factory_core.contracts.workflows` (keeping `build_retry_policy` in `worker.workflows.single_pr` so `factory-core` and `index-service` stay free of `temporalio`).
   - Move `IndexBlastRadiusProtocol` and `IndexServiceError` into `factory_core.contracts.index`.
   - Add direct `temporalio>=1.7.0` to `apps/intake/pyproject.toml` and `apps/console-api/pyproject.toml`; remove all `eidos-factory-worker` and `eidos-factory-index-service` cross-app dependencies from `apps/*/pyproject.toml` and service Dockerfiles.
   - Invoke Temporal workflows/signals by registered name constants (`SINGLE_PR_WORKFLOW_NAME`, etc.) from `intake` and `console_api`.
3. **Localize tests per package/service**:
   - Move Python tests to `packages/factory-core/tests/`, `apps/intake/tests/`, `apps/index-service/tests/`, `apps/console-api/tests/`, and `apps/worker/tests/`; keep repo-wide / cross-service tests (`test_deploy_manifests.py`, `test_policy_zero_llm_sdks.py`, `test_no_cross_service_imports.py`, `test_cross_service_breaker.py`) in root `tests/`.
   - Update `pyproject.toml` (`testpaths`, `coverage.source`, `ruff.src`, `per-file-ignores`), `.github/workflows/ci.yml`, `tests/test_policy_zero_llm_sdks.py`, `packages/factory-core/tests/test_migrations.py`, and all `INV-*` `test_binding:` fields.
4. **Per-service & per-package Diátaxis docs linked to Zensical**:
   - Add `docs/{index.md,how-to/index.md,reference/index.md,explanation/index.md}` under `packages/factory-core` and `apps/{intake,index-service,console-api,worker,console}`.
   - Mirror them into gitignored `docs/src/services/` via `docs/sync_service_docs.py` before `zensical build`, adding a `Services & Packages` nav section to `docs/zensical.toml` and `.github/workflows/docs.yml`.
5. **Upgrade PostgreSQL 16 -> 18**:
   - Bump `postgres:16-alpine` to `postgres:18-alpine` in Compose (`postgres_data:/var/lib/postgresql`), K8s (`PGDATA: /var/lib/postgresql/18/docker`, `mountPath: /var/lib/postgresql`), and `.github/workflows/ci.yml`; update `.devcontainer/devcontainer.json`, `pyproject.toml`, `README.md`, `docs/` (including PG 16 -> 18 `pg_dumpall`/restore upgrade note), `packages/factory-core/tests/test_postgres_live.py`, and `tests/test_deploy_manifests.py`.

## Implementation Plan
1. **Shared Contracts (`CNT-FACTORY-CONTRACTS`, `CMP-CORE-CONTRACTS`)**: Create `packages/factory-core/src/factory_core/contracts/{__init__,workflows,index}.py`.
2. **Relocate Packages & Enforce Layered `src/` Layout**: Move `eidos_factory/` modules into `factory_core`, `intake`, `index_service`, `console_api`, and `worker` with `api/`, `services/`, `workflows/`, `activities/`, and `__main__.py`, updating all imports, `pyproject.toml` manifests, `uv.lock`, `alembic.ini`, and the 4 Python Dockerfiles (each copying only `factory-core` + its own service).
3. **Localize Tests & Add Cross-Service Guard**: Move tests into per-member `tests/` directories, add `tests/test_no_cross_service_imports.py` (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`), update `pyproject.toml`, `tests/test_policy_zero_llm_sdks.py`, and `packages/factory-core/tests/test_migrations.py`.
4. **Per-Service Diátaxis Docs & Zensical Integration**: Add scaled Diátaxis docs under each of the 6 workspace members, update `docs/zensical.toml`, `docs/sync_service_docs.py`, `.github/workflows/docs.yml`, root `docs/src/**`, and `README.md` (`apps/console/app/components/SubmitTicketDrawer.tsx:247` placeholder updated as body-only; no `CNT-FACTORY-CONSOLE-WEB` spec mutation; containerized `worker` intentionally omits `eidos-factory-index-service` and warns before locking direct targets only).
5. **PostgreSQL 18 Upgrade**: Update `deploy/compose/docker-compose.yml`, `deploy/k8s/base/postgres.yaml`, `.github/workflows/ci.yml`, `.devcontainer/devcontainer.json`, `pyproject.toml`, and `tests/test_deploy_manifests.py` (`INV-DEPLOY-ISOLATION`).
6. **Specs, Memories & Verification Gates**: Update all mutated `eidos/` specs, reconcile `eidos/memory/mem-*.md`, run `uv lock`, `ruff`, `ty`, `pytest --cov` (`>=90%`), live PostgreSQL 18 Docker integration tests (`pytest -m postgres`), `apps/console` `typecheck && test && build`, `docs/sync_service_docs.py && zensical build --strict`, `eidos delta verify`, `eidos delta audit --strict`, fresh adversarial diff review, `eidos delta apply`, and final `eidos drift --uncommitted --json`.

## Non-Goals
- No renaming of the PyPI/uv distribution names (`eidos-factory-core`, `eidos-factory-intake`, etc.) or the `eidos-factory` CLI command name.
- No modifications to the 3 untracked proposed deltas (`dlt-2026-014`, `dlt-2026-016`, `dlt-2026-017`) or unrelated `.companion_repos` edits (`.devcontainer/post-create.sh`, `.dockerignore`, `.gitignore`).
- No empty `tutorials/` placeholder folders inside services before real tutorials exist.
