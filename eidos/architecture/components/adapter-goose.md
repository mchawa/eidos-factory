---
type: tech/component
id: CMP-ADAPTER-GOOSE
title: "Goose CLI & ACP Harness Adapter"
container: CNT-FACTORY-ADAPTERS
status: active
source_path: "src/eidos_factory/adapters/goose.py"
domain: DOM-ORCHESTRATION
---
# Component: Goose CLI & ACP Harness Adapter

## Responsibility
Implements `GooseAdapter` for `aaif-goose/goose` (Apache-2.0) supporting headless CLI JSON execution (`goose run --no-session --output-format json`) and unbuffered JSON-RPC 2.0 ACP stdio execution (`goose acp`) with strict environment allowlisting and `shell=False`.

## Public Surface
- `GooseAdapter`
- `parse_goose_usage`
