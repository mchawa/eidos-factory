---
type: tech/component
id: CMP-ADAPTER-PROTOCOL
title: "Harness Adapter Protocol & Models"
container: CNT-FACTORY-ADAPTERS
status: active
source_path: "packages/factory-core/src/factory_core/adapters/base.py"
domain: DOM-ORCHESTRATION
---
# Component: Harness Adapter Protocol & Models

## Responsibility
Defines the `HarnessAdapter` protocol and strict Pydantic `AdapterRequest`, `AdapterResult`, `AdapterUsage`, and `McpServerSpec` models decoupling ACP-only sandbox orchestration from individual coding-agent binaries. Carries `allowed_builtins`, `allowed_tool_kinds`, and HTTP-only `mcp_servers` (rejecting `stdio`, CRLF/NUL, and forbidden hop headers) while restricting `mode` strictly to `"acp"`.

## Public Surface
- `McpServerSpec`
- `AdapterUsage`
- `AdapterRequest`
- `AdapterResult`
- `HarnessAdapter`
