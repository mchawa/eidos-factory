---
type: tech/component
id: CMP-ADAPTER-GOOSE
title: "Goose ACP Harness Adapter"
container: CNT-FACTORY-ADAPTERS
status: active
source_path: "packages/factory-core/src/factory_core/adapters/goose.py"
domain: DOM-ORCHESTRATION
---
# Component: Goose ACP Harness Adapter

## Responsibility
Implements `GooseAdapter` for `aaif-goose/goose` (Apache-2.0, `v1.64.0`) executing exclusively over ACP JSON-RPC 2.0 stdio (`goose acp`) via the shared `acp` driver (`run_acp_process`), retiring legacy headless CLI execution. Enforces strict unified environment allowlisting forwarding only safe base keys, `GOOSE_*` configuration, `request.api_key_env`, and declared MCP `auth_token_env` keys (never forwarding host `HOME`, mirroring `GEMINI_API_KEY` to `GOOGLE_API_KEY`), with `shell=False`. Keeps `parse_goose_usage` exported as an alias over `parse_acp_usage`.

## Public Surface
- `GooseAdapter`
- `parse_goose_usage`
