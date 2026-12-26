---
type: delta/mutation
id: DLT-2026-013-HARDEN-MULTI-80BE
title: "Harden Multi-Replica Ops, Wire Wave Merge and Holdout, and Modularize Core Services"
status: applied
vcs:
  branch: main
  base_commit: "74c6c072bcc4250a8cdc2bafa902a09dd91d6d71"
intent:
  kind: feature
  motivation: "Fix retried ticket approval persistence in intake, move circuit-breaker state and SSE event fan-out onto PostgreSQL (migration 0004 + LISTEN/NOTIFY) for multi-replica console-api and cross-service dispatch gating, wire WaveBisectCoordinator + LockManager.select_ready_wave and HoldoutConfig end-to-end into Temporal workflows/CLI/Console, harden optional trusted-proxy auth, modularize large service files, and reconcile team memory."
mutations:
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Add migration 0004 (circuit_breaker_state table), PostgreSQL pg_notify event publishing, and listen_factory_events helper; document DEC-DB-SHARED-BREAKER-AND-PG-NOTIFY."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-DB-SHARED-BREAKER-AND-PG-NOTIFY"
      body:
        contains:
          - "004_circuit_breaker_state.sql"
          - "listen_factory_events"
  - operation: modify
    target: CMP-DB-MODELS
    details: "Add CircuitBreakerState SQLModel table model mirroring migration 0004."
    expect:
      body:
        contains:
          - "CircuitBreakerState"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Split repository.py into types.py, memory_store.py, postgres_store.py, and compatibility facade repository.py; add CircuitBreakerRecord, circuit-breaker persistence, and cross-process LISTEN/NOTIFY helpers."
    expect:
      frontmatter:
        source_path:
          - "packages/factory-core/src/eidos_factory/db/types.py"
          - "packages/factory-core/src/eidos_factory/db/memory_store.py"
          - "packages/factory-core/src/eidos_factory/db/postgres_store.py"
          - "packages/factory-core/src/eidos_factory/db/repository.py"
      body:
        contains:
          - "CircuitBreakerRecord"
          - "listen_factory_events"
          - "FACTORY_EVENTS_CHANNEL"
  - operation: modify
    target: CNT-FACTORY-CONFIG
    details: "Export HoldoutSuiteConfig from packages/factory-core/src/eidos_factory/config/__init__.py."
    expect:
      body:
        contains:
          - "HoldoutSuiteConfig"
  - operation: modify
    target: CMP-FACTORY-CONFIG-SCHEMA
    details: "Add strict HoldoutSuiteConfig (excluding allow_unsafe_host_exec) and optional x-eidos.holdout field on EidosFactoryExtension."
    expect:
      body:
        contains:
          - "HoldoutSuiteConfig"
  - operation: modify
    target: CNT-FACTORY-INTAKE
    details: "Expose CircuitBreakerOpenError and enforce persistent circuit breaker gating on POST /v1/tickets."
    expect:
      body:
        contains:
          - "CircuitBreakerOpenError"
  - operation: modify
    target: CMP-INTAKE-HTTP-APP
    details: "Fix retried ticket workflow ID regex matching (-attempt-N) during signal_approval persistence and enforce persistent circuit breaker check on ticket submission."
    expect:
      body:
        contains:
          - "CircuitBreakerOpenError"
  - operation: modify
    target: CTR-FACTORY-INTAKE-API
    details: "Bump CTR-FACTORY-INTAKE-API to 0.4.0 documenting persistent circuit-breaker 503 enforcement on POST /v1/tickets."
    expect:
      frontmatter:
        version: "0.4.0"
      body:
        contains:
          - "circuit breaker"
  - operation: add
    target: CMP-WORKFLOW-WAVE-MERGE
    details: "Introduce sandbox-safe WaveMergeWorkflow (wave_merge.py) and I/O GitWaveMergeDriver (wave_driver.py) wiring LockManager.select_ready_wave and WaveBisectCoordinator end-to-end."
    expect:
      frontmatter:
        container: "CNT-FACTORY-WORKFLOWS"
        source_path:
          - "apps/worker/src/eidos_factory/workflows/wave_merge.py"
          - "apps/worker/src/eidos_factory/workflows/wave_driver.py"
      body:
        contains:
          - "WaveMergeWorkflow"
          - "GitWaveMergeDriver"
  - operation: modify
    target: CMP-WORKFLOW-STAGE-EXECUTOR
    details: "Split executor.py into artifacts.py, sandboxes.py, and executor.py while preserving all public symbols and wiring wave merge execution helpers."
    expect:
      frontmatter:
        source_path:
          - "apps/worker/src/eidos_factory/workflows/artifacts.py"
          - "apps/worker/src/eidos_factory/workflows/sandboxes.py"
          - "apps/worker/src/eidos_factory/workflows/executor.py"
      body:
        contains:
          - "FactoryStageExecutor"
  - operation: modify
    target: CMP-WORKFLOW-WORKER
    details: "Register WaveMergeWorkflow and select_wave_candidates / execute_wave_merge activities in FactoryActivities and build_workers."
    expect:
      body:
        contains:
          - "select_wave_candidates"
          - "execute_wave_merge"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Export sandbox-safe WaveMergeWorkflow/WaveMergeInput/WaveMergeOutcome eagerly and GitWaveMergeDriver lazily via workflows/__init__.py."
    expect:
      body:
        contains:
          - "WaveMergeWorkflow"
          - "GitWaveMergeDriver"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Wire --holdout-dir/--holdout-command/--holdout-timeout and x-eidos.holdout in serve-worker (failing closed under --runner k8s), PostgreSQL LISTEN/NOTIFY in serve-console-api, and friendly optional-package errors for serve-* commands."
    expect:
      body:
        contains:
          - "CTR-FACTORY-CLI"
          - "0.10.0"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.10.0 documenting serve-worker holdout options (including fail-closed k8s guard) and PostgreSQL LISTEN/NOTIFY in serve-console-api."
    expect:
      frontmatter:
        version: "0.10.0"
      body:
        contains:
          - "--holdout-dir"
          - "--holdout-command"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-API
    details: "Document PostgreSQL-backed circuit breaker, LISTEN/NOTIFY multi-replica SSE fan-out, and POST /v1/waves/run endpoint."
    expect:
      body:
        contains:
          - "WaveTriggerReceipt"
          - "PersistentCircuitBreaker"
  - operation: modify
    target: CMP-CONSOLE-API-APP
    details: "Split app.py into clients.py, events.py, serializers.py, and app.py; persist circuit breaker in PostgreSQL, bridge SSE over LISTEN/NOTIFY, decouple top-level index_service import, and add POST /v1/waves/run."
    expect:
      frontmatter:
        source_path:
          - "apps/console-api/src/eidos_factory/console_api/clients.py"
          - "apps/console-api/src/eidos_factory/console_api/events.py"
          - "apps/console-api/src/eidos_factory/console_api/serializers.py"
          - "apps/console-api/src/eidos_factory/console_api/app.py"
      body:
        contains:
          - "WaveTriggerReceipt"
          - "PersistentCircuitBreaker"
          - "EventBroadcaster"
  - operation: modify
    target: CTR-FACTORY-CONSOLE-API
    details: "Bump CTR-FACTORY-CONSOLE-API to 0.2.0 adding POST /v1/waves/run and documenting PostgreSQL-backed circuit breaker and LISTEN/NOTIFY SSE."
    expect:
      frontmatter:
        version: "0.2.0"
      body:
        contains:
          - "/v1/waves/run"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-WEB
    details: "Add optional CONSOLE_TRUSTED_PROXY_SECRET constant-time header guard for trusted reverse-proxy headers and wire wave merge trigger action."
    expect:
      body:
        contains:
          - "CONSOLE_TRUSTED_PROXY_SECRET"
  - operation: modify
    target: SCR-WAVE-QUEUE
    details: "Bump SCR-WAVE-QUEUE to 0.2.0 adding operator Trigger Wave Merge action backed by POST /v1/waves/run."
    expect:
      frontmatter:
        version: "0.2.0"
      body:
        contains:
          - "WaveMergeWorkflow"
  - operation: modify
    target: CAP-HOSTED-FACTORY-RUNTIME
    details: "Bump CAP-HOSTED-FACTORY-RUNTIME to 0.2.0 adding CMP-WORKFLOW-WAVE-MERGE, INV-INTAKE-RETRIED-APPROVAL-PERSISTS, and INV-WAVE-WORKFLOW-END-TO-END."
    expect:
      frontmatter:
        version: "0.2.0"
        technical.components:
          - "CMP-WORKFLOW-WAVE-MERGE"
        technical.invariants.id:
          - "INV-INTAKE-RETRIED-APPROVAL-PERSISTS"
          - "INV-WAVE-WORKFLOW-END-TO-END"
  - operation: add
    target: INV-INTAKE-RETRIED-APPROVAL-PERSISTS
    details: "Bind retried workflow approval persistence invariant to tests/test_intake.py::test_intake_retried_ticket_approval_persists_db_and_audit."
    expect:
      frontmatter:
        rule: "attempt"
        test_binding: "tests/test_intake.py::test_intake_retried_ticket_approval_persists_db_and_audit"
  - operation: add
    target: INV-WAVE-WORKFLOW-END-TO-END
    details: "Bind end-to-end WaveMergeWorkflow selection, sandbox determinism, bisection, ticket transition, and breaker update invariant to tests/test_wave_merge_workflow.py::test_wave_merge_workflow_selects_bisects_and_updates_state."
    expect:
      frontmatter:
        rule: "WaveMergeWorkflow"
        test_binding: "tests/test_wave_merge_workflow.py::test_wave_merge_workflow_selects_bisects_and_updates_state"
  - operation: modify
    target: CAP-OPERATOR-CONSOLE
    details: "Bump CAP-OPERATOR-CONSOLE to 0.2.0 updating INV-CONSOLE-MUTATION-AUDIT-LOG and adding INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE, INV-CONSOLE-SSE-PG-NOTIFY, and INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET."
    expect:
      frontmatter:
        version: "0.2.0"
        technical.invariants.id:
          - "INV-CONSOLE-MUTATION-AUDIT-LOG"
          - "INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE"
          - "INV-CONSOLE-SSE-PG-NOTIFY"
          - "INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET"
  - operation: modify
    target: INV-CONSOLE-MUTATION-AUDIT-LOG
    details: "Extend INV-CONSOLE-MUTATION-AUDIT-LOG rule to include POST /v1/waves/run."
    expect:
      frontmatter:
        rule: "waves/run"
        test_binding: "tests/test_console_api.py::test_console_mutations_record_audit_events_and_enforce_guards"
  - operation: add
    target: INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE
    details: "Bind shared PostgreSQL circuit-breaker persistence and cross-service gating invariant to tests/test_console_api.py::test_circuit_breaker_persisted_and_enforced_across_services."
    expect:
      frontmatter:
        rule: "circuit_breaker_state"
        test_binding: "tests/test_console_api.py::test_circuit_breaker_persisted_and_enforced_across_services"
  - operation: add
    target: INV-CONSOLE-SSE-PG-NOTIFY
    details: "Bind cross-process PostgreSQL LISTEN/NOTIFY SSE event fan-out invariant to tests/test_console_api.py::test_console_sse_receives_cross_process_store_events."
    expect:
      frontmatter:
        rule: "LISTEN/NOTIFY"
        test_binding: "tests/test_console_api.py::test_console_sse_receives_cross_process_store_events"
  - operation: add
    target: INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET
    details: "Bind optional CONSOLE_TRUSTED_PROXY_SECRET constant-time header verification invariant to apps/console/tests/session.server.test.ts::test_trusted_proxy_secret_enforces_constant_time_fail_closed."
    expect:
      frontmatter:
        rule: "CONSOLE_TRUSTED_PROXY_SECRET"
        test_binding: "apps/console/tests/session.server.test.ts::test_trusted_proxy_secret_enforces_constant_time_fail_closed"
---
# SpecDelta: Harden Multi-Replica Ops, Wire Wave Merge and Holdout, and Modularize Core Services

## Problem Statement
An architectural audit of `eidos-factory` identified six concrete production-readiness gaps:
1. `apps/intake/src/eidos_factory/intake/app.py` fails to persist `record_ticket_approval` and `audit_events` for retried tickets (`attempts > 0`) because `_WORKFLOW_ID_RE` does not match the `-attempt-{n}` workflow ID suffix.
2. `console-api` stores circuit-breaker state and SSE fan-out purely in process memory, pinning Kubernetes `console-api` to `replicas: 1` (`Recreate`) and leaving `intake` and `worker` blind to operator breaker trips and cross-process state transitions.
3. `WaveBisectCoordinator`, `LockManager.select_ready_wave`, and `HoldoutConfig` exist as tested primitives without end-to-end Temporal workflow, CLI, or Console wiring.
4. `packages/factory-core/src/eidos_factory/db/repository.py` (2,501 LOC), `apps/worker/src/eidos_factory/workflows/executor.py` (2,130 LOC), and `apps/console-api/src/eidos_factory/console_api/app.py` (1,918 LOC) concentrate unrelated responsibilities into monolithic files, and `console-api` hard-imports `ReadOnlyIndexService` at module top level while `cli.py` lacks friendly optional-app import diagnostics.
5. `apps/console/app/lib/session.server.ts` lacks an optional cryptographic shared-secret header guard (`CONSOLE_TRUSTED_PROXY_SECRET`) when `CONSOLE_TRUSTED_USER_HEADER` is enabled.
6. `MEM-MONOREPO-UV-WORKSPACE-PEP-420-81B6` has an unreachable `verified_commit` SHA (`unverifiable`), and `MEM-REACT-ROUTER-V8-CONSOLE-AND-SINGLE-0855` carries single-replica `console-api` guidance that becomes stale once PostgreSQL circuit-breaker + `LISTEN/NOTIFY` SSE ship.

## Proposed Specification Changes
- **Persistence & Multi-Replica Fan-Out (`CNT-FACTORY-DB`, `CMP-DB-MODELS`, `CMP-DB-REPOSITORY`)**: Add Alembic migration `0004` (`004_circuit_breaker_state.sql`) + SQLModel `CircuitBreakerState`, split `db/repository.py` into `types.py`, `memory_store.py`, `postgres_store.py`, and facade `repository.py`, emit bounded `pg_notify('eidos_factory_events', ...)` payloads on operational mutations, and add `listen_factory_events`.
- **Intake Bug Fix & Breaker Enforcement (`CNT-FACTORY-INTAKE`, `CMP-INTAKE-HTTP-APP`, `CTR-FACTORY-INTAKE-API`)**: Accept optional `-attempt-\d+` in `_WORKFLOW_ID_RE` and enforce persistent circuit-breaker dispatch gating (`CircuitBreakerOpenError` -> HTTP `503`) on `POST /v1/tickets`.
- **End-to-End Wave Merge & Holdout (`CMP-WORKFLOW-WAVE-MERGE`, `CMP-WORKFLOW-STAGE-EXECUTOR`, `CMP-WORKFLOW-WORKER`, `CNT-FACTORY-WORKFLOWS`, `CNT-FACTORY-CONFIG`, `CMP-FACTORY-CONFIG-SCHEMA`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI`)**: Introduce sandbox-safe `WaveMergeWorkflow` (`wave_merge.py`) + lazy-exported `GitWaveMergeDriver` (`wave_driver.py`) wiring `LockManager.select_ready_wave` and `WaveBisectCoordinator`, expose strict `x-eidos.holdout` (`HoldoutSuiteConfig` with zero `allow_unsafe_host_exec`) and `serve-worker --holdout-*` flags (failing closed under `--runner k8s` until a K8s holdout Job runner exists), and split `executor.py` into `artifacts.py`, `sandboxes.py`, and `executor.py`.
- **Multi-Replica Console Ops & Web (`CNT-FACTORY-CONSOLE-API`, `CMP-CONSOLE-API-APP`, `CTR-FACTORY-CONSOLE-API`, `CNT-FACTORY-CONSOLE-WEB`, `SCR-WAVE-QUEUE`)**: Split `console_api/app.py` into `clients.py`, `events.py`, `serializers.py`, and `app.py`; back circuit breaker with PostgreSQL; wire SSE via `LISTEN/NOTIFY`; add `POST /v1/waves/run` + UI trigger; upgrade `deploy/k8s/base/console-api.yaml` to multi-replica `RollingUpdate`; add optional `CONSOLE_TRUSTED_PROXY_SECRET` (`CONSOLE_TRUSTED_PROXY_HEADER`, default `X-Console-Proxy-Secret`) constant-time guard in `session.server.ts`.
- **Capabilities & Invariants (`CAP-HOSTED-FACTORY-RUNTIME`, `CAP-OPERATOR-CONSOLE`)**: Extend `INV-CONSOLE-MUTATION-AUDIT-LOG` (`waves/run`) and bind `INV-INTAKE-RETRIED-APPROVAL-PERSISTS`, `INV-WAVE-WORKFLOW-END-TO-END`, `INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE`, `INV-CONSOLE-SSE-PG-NOTIFY`, and `INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET` to deterministic unit and live PostgreSQL 16 tests.

## Implementation Plan
1. **Migration 0004, Models & Modular DB Store**:
   - Add `packages/factory-core/src/eidos_factory/db/migrations/004_circuit_breaker_state.sql` and `packages/factory-core/src/eidos_factory/db/alembic/versions/0004_circuit_breaker_state.py` (`CNT-FACTORY-DB`).
   - Add `CircuitBreakerState` in `packages/factory-core/src/eidos_factory/db/models.py` (`CMP-DB-MODELS`).
   - Split `packages/factory-core/src/eidos_factory/db/repository.py` into `types.py`, `memory_store.py`, `postgres_store.py`, and facade `repository.py` (`CMP-DB-REPOSITORY`), updating `packages/factory-core/src/eidos_factory/db/__init__.py` (covered via parent `CNT-FACTORY-DB`).
   - Update `tests/test_migrations.py`, `tests/test_db_repository.py`, and `tests/test_postgres_live.py` (verifying `INV-DB-ALEMBIC-MIGRATIONS`, persistent breaker, and real PostgreSQL `LISTEN/NOTIFY`).
2. **Intake Retry Fix & Shared Breaker Enforcement**:
   - Update `apps/intake/src/eidos_factory/intake/app.py`, `apps/intake/src/eidos_factory/intake/__init__.py` (covered via parent `CNT-FACTORY-INTAKE`), and `apps/intake/src/eidos_factory/intake/openapi.yaml` (`CTR-FACTORY-INTAKE-API`).
   - Add `INV-INTAKE-RETRIED-APPROVAL-PERSISTS` and circuit-breaker gating tests in `tests/test_intake.py`.
3. **Holdout Config/CLI, WaveMergeWorkflow & Modular Executor**:
   - Add strict `HoldoutSuiteConfig` (excluding `allow_unsafe_host_exec`) to `packages/factory-core/src/eidos_factory/config/schema.py` (`CMP-FACTORY-CONFIG-SCHEMA`) and re-export in `packages/factory-core/src/eidos_factory/config/__init__.py` (`CNT-FACTORY-CONFIG`).
   - Add sandbox-safe `apps/worker/src/eidos_factory/workflows/wave_merge.py` and I/O `apps/worker/src/eidos_factory/workflows/wave_driver.py` (`CMP-WORKFLOW-WAVE-MERGE`), split `apps/worker/src/eidos_factory/workflows/executor.py` into `artifacts.py`, `sandboxes.py`, and `executor.py` (`CMP-WORKFLOW-STAGE-EXECUTOR`), update `apps/worker/src/eidos_factory/workflows/worker.py` (`CMP-WORKFLOW-WORKER`) and `apps/worker/src/eidos_factory/workflows/__init__.py` (`CNT-FACTORY-WORKFLOWS`).
   - Update `packages/factory-core/src/eidos_factory/cli.py` (`CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI`) with `--holdout-*` wiring (failing closed under `--runner k8s` when holdout is configured), `serve-console-api` PostgreSQL `LISTEN/NOTIFY` DSN wiring, and clean optional-app `ModuleNotFoundError` diagnostics.
   - Add tests in `tests/test_wave_merge_workflow.py` (`INV-WAVE-WORKFLOW-END-TO-END`, including Temporal `SandboxedWorkflowRunner` verification), `tests/test_workflows.py`, `tests/test_config.py`, `tests/test_worker.py`, `tests/test_executor.py`, and `tests/test_cli.py`.
4. **Multi-Replica Console API, K8s Manifests & Console Web**:
   - Split `apps/console-api/src/eidos_factory/console_api/app.py` into `clients.py`, `events.py`, `serializers.py`, and `app.py` (`CMP-CONSOLE-API-APP`), updating `apps/console-api/src/eidos_factory/console_api/__init__.py` (covered via parent `CNT-FACTORY-CONSOLE-API`) and `apps/console-api/src/eidos_factory/console_api/openapi.yaml` (`CTR-FACTORY-CONSOLE-API`).
   - Update `deploy/k8s/base/console-api.yaml` (`replicas: 2`, `strategy: RollingUpdate`) and `tests/test_deploy_manifests.py` (`INV-DEPLOY-ISOLATION`, body-only infra sync).
   - Update `apps/console/app/lib/session.server.ts`, `apps/console/app/lib/types.ts`, `apps/console/app/routes/console-layout.tsx`, and `apps/console/tests/session.server.test.ts` (`CNT-FACTORY-CONSOLE-WEB`, `SCR-WAVE-QUEUE`, `INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET`; `api.server.ts`, `waves.tsx`, and `api.server.test.ts` wave-trigger client changes landed in `74c6c07` alongside `DLT-2026-015`).
   - Add `INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE`, `INV-CONSOLE-SSE-PG-NOTIFY`, and `waves/run` audit-log tests in `tests/test_console_api.py`.
5. **Specs, Docs, Team Memory & Verification Gates**:
   - Co-evolve all mutated `eidos/` specs, verify `MEM-MONOREPO-UV-WORKSPACE-PEP-420-81B6`, update `MEM-REACT-ROUTER-V8-CONSOLE-AND-SINGLE-0855` (removing stale single-replica `console-api` constraint), and sync `README.md` + `docs/src/**` (body-only docs sync).
   - Run `ruff`, `ty`, `pytest --cov` (`>= 90%`), live PostgreSQL 16 integration tests (`pytest -m postgres`), `apps/console` `pnpm typecheck && test && build`, `zensical build --strict`, `eidos delta verify`, fresh adversarial diff review, `eidos delta apply`, and final `eidos drift --uncommitted --json`.

## Non-Goals
- No modifications to `eidos-ai` core (`DEC-SYS-SEPARATE-EXECUTION-PLANE`).
- No LLM SDK dependencies anywhere in Python or TypeScript (`POL-ZERO-LLM-SDKS`).
- No stdlib `json`, `PyYAML`, or `asyncpg` imports (`INV-DB-ALEMBIC-MIGRATIONS`).
- No breaking changes to existing `eidos_factory.*` import paths or `eidos-factory` CLI subcommands (`DEC-SYS-MONOREPO-APPS-PACKAGES`).
- No full OIDC/RBAC identity provider implementation inside `apps/console` (reverse-proxy forward-auth remains the multi-user auth layer, hardened with optional `CONSOLE_TRUSTED_PROXY_SECRET`).
