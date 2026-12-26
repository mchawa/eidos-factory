---
type: tech/component
id: CMP-FACTORY-CONFIG-SCHEMA
title: "Open Factory Spec v0.1 Schema Models"
container: CNT-FACTORY-CONFIG
status: active
source_path: "packages/factory-core/src/eidos_factory/config/schema.py"
domain: DOM-ORCHESTRATION
---
# Component: Open Factory Spec v0.1 Schema Models

## Responsibility
Defines strict (`extra="forbid"`) Pydantic v2 models covering Open Factory Spec v0.1 fields plus the `x-eidos` extension (including `HoldoutSuiteConfig` for out-of-repo holdout verification, strictly excluding `allow_unsafe_host_exec` so host execution can never be enabled via repository-controlled `factory.yaml`, and defaulting `x-eidos.runners.prebakedImage` to `ghcr.io/mchawa/eidos-factory/worker:0.1`), enforces env-var-only secret references, provides the unified control-plane/host-injection sandbox environment denylist (`is_forbidden_sandbox_env_key`, `validate_sandbox_env_key`), enforces `mutations` in `hashSections`, supports `allowedApprovers`, and requires `https://` for non-localhost `apiBaseUrl`.

## Public Surface
- `FORBIDDEN_SANDBOX_ENV_KEYS`
- `FORBIDDEN_SANDBOX_ENV_PREFIXES`
- `FORBIDDEN_SANDBOX_ENV_SUFFIXES`
- `is_forbidden_sandbox_env_key`
- `validate_sandbox_env_key`
- `FactoryConfig`
- `EidosFactoryExtension`
- `HoldoutSuiteConfig`
- `WorkerDefaults`
- `RepositoryRef`
- `NetworkPolicy`
- `SpecApprovalConfig`
- `MergePolicyConfig`
- `ProviderConfig`
- `RunnerLimitsConfig`
- `TemporalConfig`
