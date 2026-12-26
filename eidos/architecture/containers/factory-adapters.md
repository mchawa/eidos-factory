---
type: tech/container
id: CNT-FACTORY-ADAPTERS
title: "Coding Agent Harness Adapters"
status: active
container_type: library
runtime: "Python 3.14 / subprocess / JSON-RPC 2.0 stdio"
source_path: "packages/factory-core/src/factory_core/adapters"
domain: DOM-ORCHESTRATION
tier: extensibility

contracts:
  provides: []
  consumes: []
---
# Container: Coding Agent Harness Adapters

## Architectural Boundary
Extensibility-tier adapter package isolating `eidos-factory` from specific coding-agent binaries. Ships ACP-only dual harnesses—`GooseAdapter` (`aaif-goose/goose`, Apache-2.0, `v1.64.0`) and `OpenCodeAdapter` (`anomalyco/opencode`, MIT, `v2.6.7`)—sharing a self-contained JSON-RPC 2.0 stdio driver (`acp.py`) with HTTP `mcpServers` injection and deny-by-default `request_permission` enforcement.

## Public Surface
- `AcpRunOutcome`
- `AdapterRequest`
- `AdapterResult`
- `AdapterUsage`
- `HarnessAdapter`
- `McpServerSpec`
- `GooseAdapter`
- `OpenCodeAdapter`
- `build_acp_mcp_servers_payload`
- `get_harness_adapter`
- `list_harness_names`
- `parse_acp_usage`
- `parse_goose_usage`
- `run_acp_process`
- `select_acp_permission_outcome`
