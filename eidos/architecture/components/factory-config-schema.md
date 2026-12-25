---
type: tech/component
id: CMP-FACTORY-CONFIG-SCHEMA
title: "Open Factory Spec v0.1 Schema Models"
container: CNT-FACTORY-CONFIG
status: active
source_path: "src/eidos_factory/config/schema.py"
domain: DOM-ORCHESTRATION
---
# Component: Open Factory Spec v0.1 Schema Models

## Responsibility
Defines strict (`extra="forbid"`) Pydantic v2 models covering Open Factory Spec v0.1 fields plus the `x-eidos` extension and enforces env-var-only secret references.

## Public Surface
- `FactoryConfig`
- `EidosFactoryExtension`
- `WorkerDefaults`
- `RepositoryRef`
- `NetworkPolicy`
- `SpecApprovalConfig`
- `MergePolicyConfig`
- `ProviderConfig`
- `RunnerLimitsConfig`
- `TemporalConfig`
