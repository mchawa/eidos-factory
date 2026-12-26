---
type: tech/component
id: CMP-WORKFLOW-WAVE-MERGE
title: "Wave Merge Workflow and Git Wave Driver"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path:
  - "apps/worker/src/worker/workflows/wave_merge.py"
  - "apps/worker/src/worker/services/wave_driver.py"
domain: DOM-ORCHESTRATION
---
# Component: Wave Merge Workflow and Git Wave Driver

## Responsibility
Wires `LockManager.select_ready_wave` and `WaveBisectCoordinator` end-to-end across a Temporal sandbox-safe workflow module (`wave_merge.py`) and an I/O-performing Git wave merge driver module (`wave_driver.py`). `WaveMergeWorkflow` checks the shared PostgreSQL circuit breaker via `select_wave_candidates`, picks mutually disjoint `awaiting_merge` tickets (`select_disjoint_wave_tickets`), runs `run_wave_merge_batch` using `GitWaveMergeDriver` (isolated clone, `refs/eidos-factory/wave-base` deterministic merge-tree verification, Eidos + optional CI checks, and binary bisection on batch failure), transitions merged tickets to `merged` and isolated culprits to `blocked` (with `missed_conflict=True`), releases ticket locks, updates `wave_batches`, and persists rolling circuit-breaker trips to `circuit_breaker_state`.

## Key Responsibilities & Collaborators
- **Sandbox Split (`MEM-KEEP-WORKFLOWS-INIT-PY-LAZY-FOR-975F`)**: `workflows/wave_merge.py` imports only `datetime.timedelta`, `temporalio.workflow`, `temporalio.common.RetryPolicy`, and stdlib-only `factory_core.contracts.workflows` so Temporal's `SandboxedWorkflowRunner` loads `WaveMergeWorkflow` deterministically, while `services/wave_driver.py` performs Git subprocess and store I/O and is lazily exported from `worker/__init__.py`.
- **Collaborators**: Invokes `LockManager.select_ready_wave`, `WaveBisectCoordinator`, `WaveCircuitBreaker`, `FactoryStateStore`, and `CliEidosVerifier`; registered as activities/workflow in `CMP-WORKFLOW-WORKER` and triggered by `POST /v1/waves/run` in `CMP-CONSOLE-API-APP`.

## Public Surface
- `WaveMergeState`
- `WaveMergeInput`
- `WaveCandidateSelection`
- `WaveMergeOutcome`
- `WaveMergeWorkflow`
- `GitWaveMergeDriver`
- `select_disjoint_wave_tickets`
- `run_wave_merge_batch`

## Design Constraints & Operational Notes
- `GitWaveMergeDriver` fails closed at construction (`ValueError`) unless either `fast_forward_target` or `forge_broker` (with `repo_owner`, `repo_name`, and `state_store`) is configured, preventing waves from marking tickets `merged` without landing commits. In dynamic multi-repo mode (`wave_merge_driver is None`), `FactoryActivities.execute_wave_merge` resolves the repository's forge broker and isolated temporary clone per `repo_id` from PostgreSQL. When `fetch_remote=True`, `origin` refs are fetched before verification (using env-only HTTP Basic headers for HTTPS tokens, never argv) so hosted PR branches and post-sub-batch `main` tips are always fresh.
- `run_wave_merge_batch` claims only currently `awaiting_merge` tickets, reverts in-flight `merging` tickets and aborts the batch on `BaseException` / cancellation, marks completed partial waves terminal (`merged`) so `active_waves` never leaks, preserves `manual_override=True`, enforces a minimum rolling sample floor (`min_events >= 5`) for stateless runs, and never auto-closes an already-open circuit breaker.
- External held locks computed during candidate selection exclude each candidate's own PR-scoped locks so ready PRs holding their own post-publish merge locks remain eligible while still blocking on other tickets' conflicting scopes.
- Branch and wave refs passed to `git checkout` / `git merge` are validated against `_SAFE_REF_RE` and `".."` and invoked with `_SAFE_GIT_CONFIG_FLAGS`, `_minimal_git_env()`, and `shell=False`.
