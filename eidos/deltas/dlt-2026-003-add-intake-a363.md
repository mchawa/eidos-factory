---
type: delta/mutation
id: DLT-2026-003-ADD-INTAKE-A363
title: "Add intake HTTP server, Temporal worker, index service, wave bisection, and Compose/Kustomize deployment"
status: applied
intent:
  kind: feature
  motivation: "Deliver Phase 3 hosted runtime: Bearer-authenticated ticket & GitHub/GitLab webhook intake ASGI server, read-only Eidos context/blast-radius index service, Temporal worker daemon with per-provider semaphores, single-repo wave-bisect merge coordinator, Docker Compose stack, and cloud-agnostic Kustomize + gVisor manifests — graduating and removing placeholder CNT-FACTORY-CONTROL-PLANE."
mutations:
  - operation: add
    target: CNT-FACTORY-INTAKE
    details: "Graduate src/eidos_factory/intake into active presentation container CNT-FACTORY-INTAKE providing CTR-FACTORY-INTAKE-API."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/intake"
        status: "active"
  - operation: add
    target: CNT-FACTORY-INDEX-SERVICE
    details: "Graduate src/eidos_factory/index_service into active service container CNT-FACTORY-INDEX-SERVICE."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/index_service"
        status: "active"
  - operation: remove
    target: CNT-FACTORY-CONTROL-PLANE
    details: "Remove placeholder CNT-FACTORY-CONTROL-PLANE now that all five control-plane subsystems have graduated into dedicated active containers."
  - operation: add
    target: CMP-INTAKE-HTTP-APP
    details: "Add Starlette intake app and TemporalTicketDispatcher in src/eidos_factory/intake/app.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/intake/app.py"
      body:
        contains:
          - "create_intake_app"
  - operation: add
    target: CMP-INDEX-SERVICE-CLIENT
    details: "Add ReadOnlyIndexService and build_index_http_app in src/eidos_factory/index_service/service.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/index_service/service.py"
      body:
        contains:
          - "ReadOnlyIndexService"
  - operation: add
    target: CMP-SCHEDULER-WAVE-COORDINATOR
    details: "Add WaveBisectCoordinator in src/eidos_factory/scheduler/waves.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/scheduler/waves.py"
      body:
        contains:
          - "WaveBisectCoordinator"
  - operation: add
    target: CMP-WORKFLOW-WORKER
    details: "Add FactoryActivities, build_workers, and run_workers in src/eidos_factory/workflows/worker.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/workflows/worker.py"
      body:
        contains:
          - "build_workers"
  - operation: add
    target: CTR-FACTORY-INTAKE-API
    details: "Add OpenAPI 3.1 contract (v0.2.0) bound to src/eidos_factory/intake/openapi.yaml."
    expect:
      frontmatter:
        specification_file: "src/eidos_factory/intake/openapi.yaml"
        protocol: "openapi"
        version: "0.2.0"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Replace CNT-FACTORY-CONTROL-PLANE with CNT-FACTORY-INTAKE and CNT-FACTORY-INDEX-SERVICE in C4 Level 2 overview."
    expect:
      body:
        contains:
          - "CNT-FACTORY-INTAKE"
          - "CNT-FACTORY-INDEX-SERVICE"
        not_contains:
          - "CNT-FACTORY-CONTROL-PLANE"
  - operation: modify
    target: CNT-FACTORY-SCHEDULER
    details: "Expose WaveBisectCoordinator, WaveMergeDriver, WaveMergeError, and WaveMergeResult on CNT-FACTORY-SCHEDULER Public Surface."
    expect:
      body:
        contains:
          - "WaveBisectCoordinator"
          - "WaveMergeError"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Add find_waiting_ticket_by_pr on FactoryStateStore implementations and fetchrow on DBConnection."
    expect:
      body:
        contains:
          - "find_waiting_ticket_by_pr"
          - "DBConnection"
  - operation: modify
    target: CMP-WORKFLOW-SINGLE-PR
    details: "Carry ticket body and priority fields on TicketWorkflowInput."
    expect:
      body:
        contains:
          - "TicketWorkflowInput"
          - "priority"
  - operation: modify
    target: CMP-FORGE-BROKER-PROTOCOL
    details: "Declare ForgeBroker.forge as a covariant read-only property for GitHub/GitLab assignability under ty."
    expect:
      body:
        contains:
          - "read-only `forge` property"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Expose FactoryActivities, StageExecutor, build_workers, and run_workers on CNT-FACTORY-WORKFLOWS Public Surface."
    expect:
      body:
        contains:
          - "build_workers"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Expose serve_intake and serve_index on CMP-FACTORY-CLI-APP Public Surface."
    expect:
      body:
        contains:
          - "serve_intake"
          - "serve_index"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.4.0 documenting serve-intake and serve-index."
    expect:
      frontmatter:
        version: "0.4.0"
      body:
        contains:
          - "eidos-factory serve-intake"
          - "eidos-factory serve-index"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Record DEC-SYS-HOSTING-COMPOSE-KUSTOMIZE locking Compose + Kustomize, bundled/env-overridable Postgres & Temporal, Bearer intake auth, and GitHub + GitLab support."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-HOSTING-COMPOSE-KUSTOMIZE"
  - operation: add
    target: CAP-HOSTED-FACTORY-RUNTIME
    details: "Add CAP-HOSTED-FACTORY-RUNTIME with five test-bound runtime, security, and wave-bisection invariants."
    expect:
      frontmatter:
        technical.invariants.id:
          - "INV-INTAKE-AUTH-FAIL-CLOSED"
          - "INV-INTAKE-WEBHOOK-BOUNDED"
          - "INV-INDEX-NO-FLAG-OR-PATH-INJECTION"
          - "INV-WAVE-BISECT-ISOLATES-CULPRITS"
          - "INV-WORKER-PROVIDER-SEMAPHORE"
  - operation: add
    target: INV-INTAKE-AUTH-FAIL-CLOSED
    details: "Bind INV-INTAKE-AUTH-FAIL-CLOSED to tests/test_intake.py::test_intake_bearer_auth_and_webhook_routing."
    expect:
      frontmatter:
        rule: "constant-time"
        test_binding: "tests/test_intake.py::test_intake_bearer_auth_and_webhook_routing"
  - operation: add
    target: INV-INTAKE-WEBHOOK-BOUNDED
    details: "Bind INV-INTAKE-WEBHOOK-BOUNDED to tests/test_intake.py::test_intake_bearer_auth_and_webhook_routing."
    expect:
      frontmatter:
        rule: "HTTP 413"
        test_binding: "tests/test_intake.py::test_intake_bearer_auth_and_webhook_routing"
  - operation: add
    target: INV-INDEX-NO-FLAG-OR-PATH-INJECTION
    details: "Bind INV-INDEX-NO-FLAG-OR-PATH-INJECTION to tests/test_index_service.py::test_index_service_blocks_injection_and_serves_queries."
    expect:
      frontmatter:
        rule: "leading-dash"
        test_binding: "tests/test_index_service.py::test_index_service_blocks_injection_and_serves_queries"
  - operation: add
    target: INV-WAVE-BISECT-ISOLATES-CULPRITS
    details: "Bind INV-WAVE-BISECT-ISOLATES-CULPRITS to tests/test_wave_bisect.py::test_wave_bisect_merges_clean_and_isolates_culprits."
    expect:
      frontmatter:
        rule: "binary bisection"
        test_binding: "tests/test_wave_bisect.py::test_wave_bisect_merges_clean_and_isolates_culprits"
  - operation: add
    target: INV-WORKER-PROVIDER-SEMAPHORE
    details: "Bind INV-WORKER-PROVIDER-SEMAPHORE to tests/test_worker.py::test_factory_activities_and_provider_worker_queues."
    expect:
      frontmatter:
        rule: "max_concurrent_runs"
        test_binding: "tests/test_worker.py::test_factory_activities_and_provider_worker_queues"
tombstone:
  search_tokens:
    - "CNT-FACTORY-CONTROL-PLANE"
    - "factory-control-plane.md"
  allowed_reasons:
    - path: "eidos/deltas/dlt-2026-001-add-goose-ad39.md"
      reason: "Historical Phase 1 SpecDelta referencing placeholder container."
    - path: "eidos/deltas/dlt-2026-002-add-temporal-9ee1.md"
      reason: "Historical Phase 2 SpecDelta referencing placeholder container."
    - path: "eidos/deltas/dlt-2026-003-add-intake-a363.md"
      reason: "This SpecDelta documenting the removal."
vcs:
  branch: main
  base_commit: dc87b6f9ed978ae9f3c33e954199b5d6bd818b90
---
# SpecDelta: Add intake HTTP server, Temporal worker, index service, wave bisection, and Compose/Kustomize deployment

## Problem Statement
Phase 2 delivered Temporal workflows, single-repo conflict locking, and GitHub/GitLab Forge Brokers as library modules, but `eidos-factory` lacked runnable HTTP intake and read-only index services, a Temporal worker daemon builder, a single-repo wave-bisect merge coordinator, and self-hosted Docker Compose / Kubernetes Kustomize deployment manifests.

## Proposed Specification Changes
- Graduate `CNT-FACTORY-INTAKE` (`CTR-FACTORY-INTAKE-API`) and `CNT-FACTORY-INDEX-SERVICE`, and remove the placeholder `CNT-FACTORY-CONTROL-PLANE` with a `tombstone:` audit.
- Add `CMP-INTAKE-HTTP-APP`, `CMP-INDEX-SERVICE-CLIENT`, `CMP-SCHEDULER-WAVE-COORDINATOR`, and `CMP-WORKFLOW-WORKER`.
- Bump `CTR-FACTORY-CLI` to `0.4.0` with `eidos-factory serve-intake` and `eidos-factory serve-index`.
- Record `DEC-SYS-HOSTING-COMPOSE-KUSTOMIZE` in `SYS-EIDOS-FACTORY`.
- Add `CAP-HOSTED-FACTORY-RUNTIME` with five test-bound invariants.

## Implementation Plan
1. **Dependencies (`pyproject.toml`, `uv.lock`)**: Add `starlette` and `uvicorn` (both BSD-3-Clause; zero LLM SDKs).
2. **Scheduler & Index Service (`CNT-FACTORY-SCHEDULER`, `CNT-FACTORY-INDEX-SERVICE`)**: Add `src/eidos_factory/scheduler/waves.py` and `src/eidos_factory/index_service/service.py`.
3. **Intake & Worker (`CNT-FACTORY-INTAKE`, `CNT-FACTORY-WORKFLOWS`)**: Add `src/eidos_factory/intake/{app.py,openapi.yaml,__init__.py}` and `src/eidos_factory/workflows/worker.py`.
4. **Hosting & CLI**: Add `docker/Dockerfile.control-plane`, `deploy/compose/{docker-compose.yml,.env.example}`, `deploy/k8s/{base,overlays/gvisor}/`, `serve-intake` & `serve-index` in `src/eidos_factory/cli.py`, and update `README.md`.
5. **Tests & Governance**: Add `tests/test_{wave_bisect,index_service,intake,worker,deploy_manifests}.py` and extend `tests/test_cli.py`; verify `ruff`, `ty`, `pytest --cov`, `typos`, `eidos delta verify`, `eidos delta audit --strict`, adversarial diff review, `eidos delta apply`, and `eidos drift`.

## Non-Goals
- No live Kubernetes cluster provisioning, cloud-specific Ingress/TLS cert-manager configs, or OIDC middleware (static Bearer token chosen).
- No concrete `StageExecutor` wiring live LLM calls or automated `wave_auto` merging (Phase 4 concurrency ramp).
- No internal bare Git remote or multi-repo federation DAGs.
