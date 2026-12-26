---
type: tech/component
id: CMP-ADAPTER-OPENCODE
title: "OpenCode ACP Harness Adapter"
container: CNT-FACTORY-ADAPTERS
status: active
source_path: "packages/factory-core/src/factory_core/adapters/opencode.py"
domain: DOM-ORCHESTRATION
---
# Component: OpenCode ACP Harness Adapter

## Responsibility
Implements `OpenCodeAdapter` for `anomalyco/opencode` (MIT, `v2.6.7`) running `opencode acp` exclusively over ACP JSON-RPC 2.0 stdio with `shell=False`, isolated ephemeral `HOME`/`XDG_*` directories, env-var-referenced inline `OPENCODE_CONFIG_CONTENT` (`{env:VAR}` only, never raw secrets), `autoupdate: false`, `share: "disabled"`, `"permission": {"*": "ask"}`, and declared-only provider and MCP secret forwarding.

## Public Surface
- `OpenCodeAdapter`
