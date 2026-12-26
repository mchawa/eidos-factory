---
type: tech/component
id: CMP-ADAPTER-REGISTRY
title: "Coding Agent Harness Registry"
container: CNT-FACTORY-ADAPTERS
status: active
source_path: "packages/factory-core/src/factory_core/adapters/registry.py"
domain: DOM-ORCHESTRATION
---
# Component: Coding Agent Harness Registry

## Responsibility
Maps canonical harness identifiers (`goose`, `opencode`) to their ACP-only `HarnessAdapter` implementations and rejects unsupported harness names fail-closed.

## Public Surface
- `list_harness_names`
- `get_harness_adapter`
