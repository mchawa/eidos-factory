---
type: tech/container
id: CNT-FACTORY-CONTROL-PLANE
title: "Distributed Execution & Broker Plane (Planned)"
status: planned
container_type: service
runtime: "Python 3.11+ / Temporal / Kubernetes agent-sandbox + gVisor"
source_path:
  - "src/eidos_factory/intake"
  - "src/eidos_factory/index_service"
domain: DOM-ORCHESTRATION
tier: service

contracts:
  provides: []
  consumes: []
---
# Container: Distributed Execution & Broker Plane (Planned)

## Architectural Boundary
Placeholder boundary grouping remaining planned Phase 3 runtime packages (`intake`, `index_service`). Each subsystem graduates into its own standalone `CNT-*` specification via SpecDelta once implemented.
