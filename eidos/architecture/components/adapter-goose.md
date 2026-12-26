---
type: tech/component
id: CMP-ADAPTER-GOOSE
title: "Goose CLI & ACP Harness Adapter"
container: CNT-FACTORY-ADAPTERS
status: active
source_path: "packages/factory-core/src/eidos_factory/adapters/goose.py"
domain: DOM-ORCHESTRATION
---
# Component: Goose CLI & ACP Harness Adapter

## Responsibility
Implements `GooseAdapter` for `aaif-goose/goose` (Apache-2.0) supporting headless CLI JSON execution (`goose run --no-session --output-format json --text=<prompt>`) and deadlock-free `selectors`-based JSON-RPC 2.0 ACP stdio execution (`goose acp`, `run_acp_process`) with process-group termination, strict unified environment allowlisting (never forwarding host `HOME`, mirroring `GEMINI_API_KEY` to `GOOGLE_API_KEY`), `toolCall.kind` / `stopReason` enforcement, and `shell=False`.

## Public Surface
- `GooseAdapter`
- `parse_goose_usage`
