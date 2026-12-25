---
type: delta/mutation
id: DLT-2026-002-ADD-TEMPORAL-9EE1
title: "Add Temporal workflows, single-repo locks, and GitHub/GitLab forge brokers"
status: applied
intent:
  kind: feature
  motivation: "Deliver Phase 2 orchestration primitives: Temporal durable workflows (Option 1 single-PR, Direct, Exploration isolation, Delta archive), single-repo blast-radius conflict locking and centralized spec ID allocation backed by PostgreSQL, fail-closed SpecDelta approval hashing, and scoped GitHub + GitLab Forge Brokers."
mutations:
  - operation: add
    target: CNT-FACTORY-FORGE-BROKER
    details: "Graduate src/eidos_factory/forge_broker into active container CNT-FACTORY-FORGE-BROKER (tier: extensibility)."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/forge_broker"
        status: "active"
  - operation: add
    target: CNT-FACTORY-SCHEDULER
    details: "Graduate src/eidos_factory/scheduler into active container CNT-FACTORY-SCHEDULER (tier: core)."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/scheduler"
        status: "active"
  - operation: add
    target: CNT-FACTORY-WORKFLOWS
    details: "Graduate src/eidos_factory/workflows into active container CNT-FACTORY-WORKFLOWS (tier: service)."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/workflows"
        status: "active"
  - operation: modify
    target: CNT-FACTORY-CONTROL-PLANE
    details: "Narrow planned container CNT-FACTORY-CONTROL-PLANE to remaining Phase 3 packages (intake, index_service)."
    expect:
      frontmatter:
        status: "planned"
      body:
        not_contains:
          - "`scheduler`"
          - "`workflows`"
          - "`forge_broker`"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Record graduated Phase 2 containers in the C4 Level 2 overview table."
    expect:
      body:
        contains:
          - "CNT-FACTORY-SCHEDULER"
          - "CNT-FACTORY-FORGE-BROKER"
          - "CNT-FACTORY-WORKFLOWS"
  - operation: add
    target: CMP-DB-REPOSITORY
    details: "Add FactoryStateStore, InMemoryFactoryStateStore, and PostgresFactoryStateStore in src/eidos_factory/db/repository.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/db/repository.py"
      body:
        contains:
          - "PostgresFactoryStateStore"
  - operation: add
    target: CMP-GATEKEEPER-SPEC-APPROVAL
    details: "Add fail-closed SpecDelta frontmatter parsing and approval evaluation in src/eidos_factory/gatekeeper/spec_approval.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/gatekeeper/spec_approval.py"
      body:
        contains:
          - "evaluate_spec_approval"
  - operation: modify
    target: CNT-FACTORY-GATEKEEPER
    details: "Export spec approval verification helpers from CNT-FACTORY-GATEKEEPER Public Surface."
    expect:
      body:
        contains:
          - "evaluate_spec_approval"
  - operation: add
    target: CMP-SCHEDULER-LOCK-MANAGER
    details: "Add LockManager, WaveCandidate, and build_lock_requests in src/eidos_factory/scheduler/locks.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/scheduler/locks.py"
      body:
        contains:
          - "LockManager"
  - operation: add
    target: CMP-SCHEDULER-SPEC-ALLOCATOR
    details: "Add SpecIdAllocator in src/eidos_factory/scheduler/spec_allocator.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/scheduler/spec_allocator.py"
      body:
        contains:
          - "SpecIdAllocator"
  - operation: add
    target: CMP-FORGE-BROKER-PROTOCOL
    details: "Add ForgeBroker protocol, models, and secret/path helpers in src/eidos_factory/forge_broker/base.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/forge_broker/base.py"
      body:
        contains:
          - "ForgeBroker"
  - operation: add
    target: CMP-FORGE-BROKER-GITHUB
    details: "Add GitHubForgeBroker in src/eidos_factory/forge_broker/github.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/forge_broker/github.py"
      body:
        contains:
          - "GitHubForgeBroker"
  - operation: add
    target: CMP-FORGE-BROKER-GITLAB
    details: "Add GitLabForgeBroker in src/eidos_factory/forge_broker/gitlab.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/forge_broker/gitlab.py"
      body:
        contains:
          - "GitLabForgeBroker"
  - operation: add
    target: CMP-WORKFLOW-SINGLE-PR
    details: "Add Temporal SinglePRTicketWorkflow in src/eidos_factory/workflows/single_pr.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/workflows/single_pr.py"
      body:
        contains:
          - "SinglePRTicketWorkflow"
  - operation: add
    target: CMP-WORKFLOW-ARCHIVE
    details: "Add Temporal DeltaArchiveWorkflow in src/eidos_factory/workflows/archive.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/workflows/archive.py"
      body:
        contains:
          - "DeltaArchiveWorkflow"
  - operation: modify
    target: CNT-FACTORY-CONFIG
    details: "Expose TemporalConfig and load_unique_yaml_mapping on CNT-FACTORY-CONFIG Public Surface."
    expect:
      body:
        contains:
          - "TemporalConfig"
          - "load_unique_yaml_mapping"
  - operation: modify
    target: CMP-FACTORY-CONFIG-SCHEMA
    details: "Add forge fields on RepositoryRef and TemporalConfig on EidosFactoryExtension."
    expect:
      body:
        contains:
          - "TemporalConfig"
  - operation: modify
    target: CMP-FACTORY-CONFIG-LOADER
    details: "Export reusable load_unique_yaml_mapping helper."
    expect:
      body:
        contains:
          - "load_unique_yaml_mapping"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Add spec_hash command handler to CMP-FACTORY-CLI-APP Public Surface."
    expect:
      body:
        contains:
          - "spec_hash"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.3.0 with eidos-factory spec-hash."
    expect:
      frontmatter:
        version: "0.3.0"
      body:
        contains:
          - "eidos-factory spec-hash"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Record DEC-SYS-ORCHESTRATOR-TEMPORAL, DEC-SYS-TOPOLOGY-SINGLE-REPO, and DEC-SYS-FORGE-GITHUB-GITLAB."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-ORCHESTRATOR-TEMPORAL"
          - "DEC-SYS-TOPOLOGY-SINGLE-REPO"
          - "DEC-SYS-FORGE-GITHUB-GITLAB"
  - operation: add
    target: CAP-ORCHESTRATION-AND-BROKERING
    details: "Add CAP-ORCHESTRATION-AND-BROKERING with seven test-bound orchestration, locking, approval, and forge security invariants."
    expect:
      frontmatter:
        technical.invariants.id:
          - "INV-SPEC-ALLOC-UNIQUE"
          - "INV-LOCK-DISJOINT-WRITE"
          - "INV-APPROVAL-HASH-FAIL-CLOSED"
          - "INV-FORGE-WEBHOOK-AUTH"
          - "INV-FORGE-NO-SECRET-LEAK"
          - "INV-FORGE-MERGE-SHA-GUARD"
          - "INV-WORKFLOW-RELEASES-LOCKS"
  - operation: add
    target: INV-SPEC-ALLOC-UNIQUE
    details: "Bind INV-SPEC-ALLOC-UNIQUE to tests/test_scheduler.py::test_spec_allocator_produces_unique_repo_scoped_ids."
    expect:
      frontmatter:
        rule: "duplicate IDs"
        test_binding: "tests/test_scheduler.py::test_spec_allocator_produces_unique_repo_scoped_ids"
  - operation: add
    target: INV-LOCK-DISJOINT-WRITE
    details: "Bind INV-LOCK-DISJOINT-WRITE to tests/test_scheduler.py::test_lock_manager_disjoint_writes_and_wave_selection."
    expect:
      frontmatter:
        rule: "overlapping write locks"
        test_binding: "tests/test_scheduler.py::test_lock_manager_disjoint_writes_and_wave_selection"
  - operation: add
    target: INV-APPROVAL-HASH-FAIL-CLOSED
    details: "Bind INV-APPROVAL-HASH-FAIL-CLOSED to tests/test_spec_approval.py::test_spec_approval_allows_status_rebase_and_fails_closed."
    expect:
      frontmatter:
        rule: "fail closed"
        test_binding: "tests/test_spec_approval.py::test_spec_approval_allows_status_rebase_and_fails_closed"
  - operation: add
    target: INV-FORGE-WEBHOOK-AUTH
    details: "Bind INV-FORGE-WEBHOOK-AUTH to tests/test_forge_brokers.py::test_forge_webhook_auth_and_secret_redaction."
    expect:
      frontmatter:
        rule: "constant-time comparison"
        test_binding: "tests/test_forge_brokers.py::test_forge_webhook_auth_and_secret_redaction"
  - operation: add
    target: INV-FORGE-NO-SECRET-LEAK
    details: "Bind INV-FORGE-NO-SECRET-LEAK to tests/test_forge_brokers.py::test_forge_webhook_auth_and_secret_redaction."
    expect:
      frontmatter:
        rule: "never embed credential values"
        test_binding: "tests/test_forge_brokers.py::test_forge_webhook_auth_and_secret_redaction"
  - operation: add
    target: INV-FORGE-MERGE-SHA-GUARD
    details: "Bind INV-FORGE-MERGE-SHA-GUARD to tests/test_forge_brokers.py::test_github_and_gitlab_single_pr_lifecycle_and_sha_guard."
    expect:
      frontmatter:
        rule: "expected_sha"
        test_binding: "tests/test_forge_brokers.py::test_github_and_gitlab_single_pr_lifecycle_and_sha_guard"
  - operation: add
    target: INV-WORKFLOW-RELEASES-LOCKS
    details: "Bind INV-WORKFLOW-RELEASES-LOCKS to tests/test_workflows.py::test_planned_single_pr_workflow_and_lock_release_invariant."
    expect:
      frontmatter:
        rule: "finally block"
        test_binding: "tests/test_workflows.py::test_planned_single_pr_workflow_and_lock_release_invariant"
vcs:
  branch: main
  base_commit: 046a27f1ca85f3924c668e225298cb589ad19536
---
# SpecDelta: Add Temporal workflows, single-repo locks, and GitHub/GitLab forge brokers

## Problem Statement
Phase 1 delivered single-ticket Goose execution inside a local Docker sandbox, but `eidos-factory` lacked centralized `DLT-*`/`EXP-*` sequence allocation, single-repo blast-radius conflict locks, fail-closed Option 1 SpecDelta approval parsing, scoped GitHub and GitLab forge brokers, and durable Temporal workflow definitions.

## Proposed Specification Changes
- Graduate `CNT-FACTORY-FORGE-BROKER`, `CNT-FACTORY-SCHEDULER`, and `CNT-FACTORY-WORKFLOWS` out of `CNT-FACTORY-CONTROL-PLANE` (leaving `intake` and `index_service` planned).
- Add `CMP-DB-REPOSITORY`, `CMP-GATEKEEPER-SPEC-APPROVAL`, `CMP-SCHEDULER-LOCK-MANAGER`, `CMP-SCHEDULER-SPEC-ALLOCATOR`, `CMP-FORGE-BROKER-PROTOCOL`, `CMP-FORGE-BROKER-GITHUB`, `CMP-FORGE-BROKER-GITLAB`, `CMP-WORKFLOW-SINGLE-PR`, and `CMP-WORKFLOW-ARCHIVE`.
- Extend `CNT-FACTORY-CONFIG` (`RepositoryRef` forge/secret/URL fields, `TemporalConfig`, `load_unique_yaml_mapping`) and `CTR-FACTORY-CLI` (`0.3.0`, `eidos-factory spec-hash`).
- Record `DEC-SYS-ORCHESTRATOR-TEMPORAL`, `DEC-SYS-TOPOLOGY-SINGLE-REPO`, and `DEC-SYS-FORGE-GITHUB-GITLAB` in `SYS-EIDOS-FACTORY`.
- Add `CAP-ORCHESTRATION-AND-BROKERING` with seven test-bound security and correctness invariants.

## Implementation Plan
1. **Dependencies (`pyproject.toml`, `uv.lock`)**: Add permissive OSS runtime dependencies `httpx` (BSD-3-Clause), `temporalio` (MIT), and `asyncpg` (Apache-2.0) — zero LLM SDKs (`POL-ZERO-LLM-SDKS`).
2. **Config & DB (`CNT-FACTORY-CONFIG`, `CNT-FACTORY-DB`)**: Extend `src/eidos_factory/config/schema.py` and `loader.py` (`config/__init__.py` covered via parent `CNT-FACTORY-CONFIG`), and implement `src/eidos_factory/db/repository.py` + `src/eidos_factory/db/__init__.py` (`CNT-FACTORY-DB` covered via `CMP-DB-REPOSITORY`).
3. **Gatekeeper & Scheduler (`CNT-FACTORY-GATEKEEPER`, `CNT-FACTORY-SCHEDULER`)**: Implement `src/eidos_factory/gatekeeper/spec_approval.py`, `src/eidos_factory/scheduler/spec_allocator.py`, `src/eidos_factory/scheduler/locks.py`, and package `__init__.py` exports.
4. **Forge Brokers (`CNT-FACTORY-FORGE-BROKER`)**: Implement `src/eidos_factory/forge_broker/{base,github,gitlab,__init__}.py`.
5. **Temporal Workflows (`CNT-FACTORY-WORKFLOWS`)**: Implement `src/eidos_factory/workflows/{single_pr,archive,__init__}.py`.
6. **CLI, Docs & Tests**: Add `spec-hash` to `src/eidos_factory/cli.py`, update `docs/design.md` §13, and add `tests/test_{db_repository,spec_approval,scheduler,forge_brokers,workflows}.py` plus extensions to `tests/test_{config,cli}.py`.

## Non-Goals
- No live Temporal worker daemon entrypoint or Kubernetes `agent-sandbox` / gVisor manifests yet (Phase 3).
- No webhook HTTP server / `intake` service or read-only Eidos `index_service` yet (Phase 3).
- No internal bare Git remote broker adapter or multi-repo federation DAGs yet.
- No automated `wave_auto` merging without human sign-off.
