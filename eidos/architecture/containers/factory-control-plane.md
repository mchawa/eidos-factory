---
type: tech/container
id: CNT-FACTORY-CONTROL-PLANE
title: "Distributed Execution & Broker Plane (Planned)"
status: planned
container_type: service
runtime: "Python 3.11+ / Temporal or Hatchet / Kubernetes agent-sandbox + gVisor"
source_path:
  - "src/eidos_factory/intake"
  - "src/eidos_factory/index_service"
  - "src/eidos_factory/scheduler"
  - "src/eidos_factory/workflows"
  - "src/eidos_factory/runner"
  - "src/eidos_factory/adapters"
  - "src/eidos_factory/forge_broker"
domain: DOM-ORCHESTRATION
tier: service

contracts:
  provides: []
  consumes: []
---
# Container: Distributed Execution & Broker Plane (Planned)

## Architectural Boundary
Placeholder boundary grouping planned Phase 1–3 runtime packages (`intake`, `index_service`, `scheduler`, `workflows`, `runner`, `adapters`, `forge_broker`). Each subsystem will graduate into its own standalone `CNT-*` specification via SpecDelta once implemented.
