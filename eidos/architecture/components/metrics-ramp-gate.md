---
type: tech/component
id: CMP-METRICS-RAMP-GATE
title: "Readiness Metrics, Ramp Gate & Wave Circuit Breaker"
container: CNT-FACTORY-METRICS
status: active
source_path: "packages/factory-core/src/eidos_factory/metrics/ramp.py"
domain: DOM-ORCHESTRATION
---
# Component: Readiness Metrics, Ramp Gate & Wave Circuit Breaker

## Responsibility
Aggregates unique `TicketMetricSample` cohorts (rejecting duplicate `ticket_id` entries) into `ReadinessMetrics`, evaluates `evaluate_ramp_gate` along `CONCURRENCY_RAMP_LADDER` (supporting `require_holdout` and rolling back on severe holdout failure rates exceeding `2x max_holdout_failure_rate`), and manages sliding-window `WaveCircuitBreaker` transitions (`closed` -> `open` -> `half_open`) with a side-effect-free `.state` property, `probe_timeout_seconds` recovery for wedged probes, and stale/non-probe outcome filtering.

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
