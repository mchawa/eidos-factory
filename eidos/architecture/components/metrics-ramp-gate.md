---
type: tech/component
id: CMP-METRICS-RAMP-GATE
title: "Readiness Metrics, Ramp Gate & Wave Circuit Breaker"
container: CNT-FACTORY-METRICS
status: active
source_path: "src/eidos_factory/metrics/ramp.py"
domain: DOM-ORCHESTRATION
---
# Component: Readiness Metrics, Ramp Gate & Wave Circuit Breaker

## Responsibility
Aggregates `TicketMetricSample` cohorts into `ReadinessMetrics`, evaluates `evaluate_ramp_gate` along `CONCURRENCY_RAMP_LADDER`, and manages sliding-window `WaveCircuitBreaker` transitions (`closed` -> `open` -> `half_open`).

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
