---
type: design/screen
id: SCR-MISSION-CONTROL
title: "Mission Control & Concurrency Ramp"
status: active
version: "0.1.0"
route: "/"
states:
  - name: loading
    description: "Skeleton gauges while fetching /v1/overview and /v1/metrics/readiness."
  - name: active
    description: "Displays 14-state pipeline funnel, 5->1000 ramp ladder, 4 core readiness metrics, provider semaphore bars, and circuit breaker controls."
  - name: degraded
    description: "Warning banner when WaveCircuitBreaker is open or orchestrator/index-service health reports unavailable."
---
# Screen: Mission Control & Concurrency Ramp

Primary operator home screen showing live pipeline throughput, readiness ramp evaluation (`evaluate_ramp_gate`), per-provider concurrency saturation, and immediate Wave Circuit Breaker trip/reset plus Delta Archive trigger controls.
