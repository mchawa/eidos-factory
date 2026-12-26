---
type: tech/component
id: CMP-ADAPTER-PROTOCOL
title: "Harness Adapter Protocol & Models"
container: CNT-FACTORY-ADAPTERS
status: active
source_path: "packages/factory-core/src/eidos_factory/adapters/base.py"
domain: DOM-ORCHESTRATION
---
# Component: Harness Adapter Protocol & Models

## Responsibility
Defines the `HarnessAdapter` protocol and strict Pydantic `AdapterRequest`, `AdapterResult`, and `AdapterUsage` models decoupling sandbox orchestration from individual coding-agent CLIs.

## Public Surface
- `AdapterUsage`
- `AdapterRequest`
- `AdapterResult`
- `HarnessAdapter`
