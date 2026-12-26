---
type: tech/component
id: CMP-ADAPTER-ACP
title: "Shared ACP JSON-RPC 2.0 Driver"
container: CNT-FACTORY-ADAPTERS
status: active
source_path: "packages/factory-core/src/factory_core/adapters/acp.py"
domain: DOM-ORCHESTRATION
---
# Component: Shared ACP JSON-RPC 2.0 Driver

## Responsibility
Implements the self-contained ACP JSON-RPC 2.0 stdio transport (`stdlib` + `orjson` only, zero `factory_core.*` imports) shared by `GooseAdapter` and `OpenCodeAdapter` locally and inside Kubernetes sandbox Job Pods via `/opt/eidos/bin/eidos_acp_runner.py`. Handles deadlock-free `selectors`-based stdio multiplexing, process-group termination, HTTP `mcpServers` injection into `session/new`, deny-by-default `request_permission` gating (enforcing `allowed_builtins`, `allowed_tool_kinds`, read-only denials, and per-server MCP `allowed_tools`), usage extraction, and secret value redaction.

## Public Surface
- `AcpRunOutcome`
- `build_acp_mcp_servers_payload`
- `select_acp_permission_outcome`
- `parse_acp_usage`
- `run_acp_process`
