---
type: delta/mutation
id: DLT-2026-010-POLISH-SCHEDULER-ECF7
title: "Polish Scheduler Scaling, Ramp Gate, Worker Prompts, Policy Tests, Team Memory, and Docs"
status: applied
intent:
  kind: enabler
  motivation: >-
    Close Batch 4 deep-review findings across O(H + N*M) wave selection, brownfield SpecDelta/Exploration
    sequence seeding, wave-bisection budget and broken-main guards, ramp-gate and circuit-breaker edge cases,
    sandbox-compatible worker prompt templates loaded by FactoryStageExecutor, full transitive/AST enforcement
    of POL-ZERO-LLM-SDKS, capability domain hygiene, team operational memories, and Zensical documentation parity.
mutations:
  - target: CMP-DB-REPOSITORY
    operation: modify
    details: "Add monotonic GREATEST advance_spec_seq to FactoryStateStore, InMemoryFactoryStateStore, and PostgresFactoryStateStore."
    expect:
      body:
        contains:
          - "advance_spec_seq"
  - target: CMP-SCHEDULER-LOCK-MANAGER
    operation: modify
    details: "Optimize LockManager.select_ready_wave to O(H + N*M) using indexed held_writes/held_reads sets."
    expect:
      body:
        contains:
          - "O(H + N*M)"
  - target: CMP-SCHEDULER-SPEC-ALLOCATOR
    operation: modify
    details: "Add SpecIdAllocator.seed_from_existing_specs scanning active and archived deltas/explorations."
    expect:
      body:
        contains:
          - "seed_from_existing_specs"
  - target: CMP-SCHEDULER-WAVE-COORDINATOR
    operation: modify
    details: "Add optional max_wave_calls budget and check_baseline broken-main guard to WaveBisectCoordinator.merge_wave."
    expect:
      body:
        contains:
          - "max_wave_calls"
          - "check_baseline"
  - target: CMP-METRICS-RAMP-GATE
    operation: modify
    details: "Reject duplicate ticket_ids, support require_holdout and severe holdout rollback (>2x), and harden WaveCircuitBreaker (side-effect-free state, probe_timeout_seconds, stale outcome filtering)."
    expect:
      body:
        contains:
          - "require_holdout"
          - "probe_timeout_seconds"
  - target: CMP-WORKFLOW-STAGE-EXECUTOR
    operation: modify
    details: "Load repository workers/<role>/worker.md prompt templates safely (stripping frontmatter, rejecting symlinks/traversal) in FactoryStageExecutor."
    expect:
      body:
        contains:
          - "workers/<role>/worker.md"
  - target: CAP-CONFIG-VALIDATION
    operation: modify
    details: "Align CAP-CONFIG-VALIDATION frontmatter domain to DOM-GOVERNANCE matching eidos/domains/governance/."
    expect:
      frontmatter:
        domain: DOM-GOVERNANCE
vcs:
  branch: main
  base_commit: 21790ce26b9fb1450b34fa45ddc12bacdb07ed23
---
# SpecDelta: Polish Scheduler Scaling, Ramp Gate, Worker Prompts, Policy Tests, Team Memory, and Docs

## Problem Statement
Remaining Batch 4 findings from the deep review identified quadratic $O(N^2 \cdot M)$ wave selection in `LockManager.select_ready_wave`, missing brownfield `DLT-*`/`EXP-*` sequence seeding, unbounded wave bisection and broken-main false culprit attribution in `WaveBisectCoordinator`, duplicate-sample distortion, missing `require_holdout` / severe holdout rollback, mutating `.state` property, wedged half-open probe, and stale outcome races in `metrics/ramp.py`, worker prompts referencing `origin/main` or non-JSON review output while unused by `FactoryStageExecutor`, incomplete `POL-ZERO-LLM-SDKS` coverage (`optional-dependencies`, `uv.lock`, and `src/` AST imports), a `DOM-ORCHESTRATION` vs `DOM-GOVERNANCE` mismatch in `CAP-CONFIG-VALIDATION`, missing team memories for non-obvious parser/sandbox invariants, and stale image/Alembic/schema references in `README.md` and `docs/src/`.

## Proposed Specification Changes
- Add monotonic `advance_spec_seq` (`GREATEST`) to `CMP-DB-REPOSITORY` and `seed_from_existing_specs` to `CMP-SCHEDULER-SPEC-ALLOCATOR`.
- Optimize `LockManager.select_ready_wave` in `CMP-SCHEDULER-LOCK-MANAGER` to $O(H + N \cdot M)$.
- Add `max_wave_calls` and `check_baseline` guards to `WaveBisectCoordinator.merge_wave` in `CMP-SCHEDULER-WAVE-COORDINATOR`.
- Harden `compute_readiness_metrics`, `evaluate_ramp_gate`, and `WaveCircuitBreaker` in `CMP-METRICS-RAMP-GATE`.
- Update `workers/{builder,reviewer,planner}/worker.md` and wire safe `workers/<role>/worker.md` template loading in `CMP-WORKFLOW-STAGE-EXECUTOR`.
- Expand `tests/test_policy_zero_llm_sdks.py` across `pyproject.toml`, `uv.lock`, and all `src/eidos_factory/**/*.py` AST imports.
- Fix `CAP-CONFIG-VALIDATION` domain to `DOM-GOVERNANCE`, record operational team memories under `eidos/memory/`, and reconcile `README.md` + `docs/src/**`.

## Implementation Plan
1. Update `db/repository.py`, `scheduler/{locks,spec_allocator,waves}.py`, `metrics/ramp.py`, `workers/{builder,reviewer,planner}/worker.md`, and `workflows/executor.py`.
2. Expand unit and live-Postgres tests (`test_scheduler.py`, `test_wave_bisect.py`, `test_metrics_ramp.py`, `test_scale_ramp.py`, `test_executor.py`, `test_policy_zero_llm_sdks.py`, `test_postgres_live.py`).
3. Fix `CAP-CONFIG-VALIDATION`, co-evolve component specs, record `MEM-*` team memories, and reconcile `README.md` and `docs/src/**`.
4. Run full local verification, fresh read-only diff audit, `eidos delta apply DLT-2026-010-POLISH-SCHEDULER-ECF7`, post-apply strict drift check, commit, push, and verify green GitHub Actions across `CI`, `Eidos Living Spec Drift Gate`, and `Documentation`.
