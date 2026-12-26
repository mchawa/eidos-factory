---
type: tech/container
id: CNT-FACTORY-METRICS
title: "Readiness Metrics, Ramp Gate & Circuit Breaker"
status: active
container_type: library
runtime: "Python 3.14"
source_path: "packages/factory-core/src/eidos_factory/metrics"
domain: DOM-ORCHESTRATION
tier: core

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-METRICS-RAMP-GATE-PURE
    title: "Pure Deterministic Readiness & Ramp-Gate Evaluation"
    decision: "Compute the 4 core readiness metrics, 5->25->100->500->1000 ramp ladder decisions, and rolling WaveCircuitBreaker transitions as pure stdlib Python functions over typed TicketMetricSample snapshots."
    rationale: "Decouples concurrency gating from live Prometheus/Grafana infrastructure so CLI audits, offline simulations, and CI gates run identically without external SaaS or telemetry servers."
    rejected_alternatives:
      - option: "Embed Prometheus/OpenTelemetry collector dependency in core"
        reason_rejected: "Adds operational overhead before concurrency exceeds single-VPS or small K8s deployments."
---
# Container: Readiness Metrics, Ramp Gate & Circuit Breaker

## Architectural Boundary
Core library evaluating the 4 Phase 4 readiness metrics (merge success rate, wave CI/merge-queue latency, missed conflict rate, cost per merged PR plus revert and holdout failure rates), concurrency ramp promotion/hold/rollback decisions along `5 -> 25 -> 100 -> 500 -> 1000`, and rolling failure-rate circuit breaking.

## Public Surface
- `CONCURRENCY_RAMP_LADDER`
- `BreakerState`
- `RampAction`
- `RampDecision`
- `RampThresholds`
- `ReadinessMetrics`
- `TicketMetricSample`
- `WaveCircuitBreaker`
- `compute_readiness_metrics`
- `evaluate_ramp_gate`
