---
type: product/capability
id: CAP-CONCURRENCY-RAMP
title: "Phase 4 StageExecutor, Holdout Gate & Concurrency Ramp"
domain: DOM-ORCHESTRATION
status: active
version: "0.1.0"

business:
  personas:
    - eidos/personas/factory-operator.md
    - eidos/personas/autonomous-worker.md
  policies:
    - eidos/policies/zero-llm-sdks.md

technical:
  containers:
    - "CNT-FACTORY-METRICS"
    - "CNT-FACTORY-GATEKEEPER"
    - "CNT-FACTORY-WORKFLOWS"
  components:
    - "CMP-METRICS-RAMP-GATE"
    - "CMP-GATEKEEPER-HOLDOUT"
    - "CMP-WORKFLOW-STAGE-EXECUTOR"
  contracts:
    - "CTR-FACTORY-CLI"
  invariants:
    - id: INV-METRICS-RAMP-GATE
      rule: "evaluate_ramp_gate must promote along CONCURRENCY_RAMP_LADDER (5, 25, 100, 500, 1000) only when sample size, merge success rate, missed conflict rate, revert rate, and holdout failure rate thresholds pass and the circuit breaker is closed."
      test_binding: "packages/factory-core/tests/test_metrics_ramp.py::test_readiness_metrics_and_ramp_gate"
    - id: INV-CIRCUIT-BREAKER-TRIPS
      rule: "WaveCircuitBreaker must open when rolling failure rate reaches threshold after min_events, transition to half_open after cooldown_seconds, and close only on a successful probe."
      test_binding: "packages/factory-core/tests/test_metrics_ramp.py::test_wave_circuit_breaker_transitions"
    - id: INV-GATEKEEPER-HOLDOUT-OUT-OF-REPO
      rule: "run_holdout_suite must reject any suite_dir equal to, nested inside, or an ancestor of workspace_dir and strip ambient secrets before running with shell=False."
      test_binding: "packages/factory-core/tests/test_holdout.py::test_holdout_gate_isolation_and_execution"
    - id: INV-EXECUTOR-LIVE-SPEC-HASH
      rule: "FactoryStageExecutor must verify Draft PR SpecDelta hashes via evaluate_spec_approval at the pinned head SHA before and after builder execution, require passing independent review, and verify patch_sha256 before publishing."
      test_binding: "apps/worker/tests/test_executor.py::test_stage_executor_lifecycle_and_tamper_rejection"
    - id: INV-SCALE-100-TICKET-WAVE
      rule: "A synthetic 100-ticket mixed wave must allocate 100 unique DLT-* IDs, prevent overlapping held write locks, isolate culprits via wave bisection without dropping healthy PRs, and feed readiness metrics."
      test_binding: "packages/factory-core/tests/test_scale_ramp.py::test_100_ticket_mixed_wave_and_ramp_simulation"
---
# Capability: Phase 4 StageExecutor, Holdout Gate & Concurrency Ramp

## Job To Be Done (JTBD)
Safely scale `eidos-factory` concurrency along `5 -> 25 -> 100 -> 500 -> 1000` using a concrete zero-LLM-SDK `FactoryStageExecutor`, SHA-pinned Option 1 Draft PR re-hashing, out-of-repo holdout verification, sliding-window circuit breaking, and deterministic readiness gates.
