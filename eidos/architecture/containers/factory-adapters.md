---
type: tech/container
id: CNT-FACTORY-ADAPTERS
title: "Coding Agent Harness Adapters"
status: active
container_type: library
runtime: "Python 3.14 / subprocess / JSON-RPC 2.0 stdio"
source_path: "packages/factory-core/src/eidos_factory/adapters"
domain: DOM-ORCHESTRATION
tier: extensibility

contracts:
  provides: []
  consumes: []
---
# Container: Coding Agent Harness Adapters

## Architectural Boundary
Extensibility-tier adapter package isolating `eidos-factory` from specific coding-agent binaries. Phase 1 ships `GooseAdapter` (`aaif-goose/goose`, Apache-2.0) supporting headless CLI JSON (`goose run`) and ACP JSON-RPC 2.0 stdio (`goose acp`) modes.

## Public Surface
- `AdapterRequest`
- `AdapterResult`
- `AdapterUsage`
- `HarnessAdapter`
- `GooseAdapter`
- `parse_goose_usage`
