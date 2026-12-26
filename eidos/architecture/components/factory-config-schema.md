---
type: tech/component
id: CMP-FACTORY-CONFIG-SCHEMA
title: "Open Factory Spec v0.1 Schema Models"
container: CNT-FACTORY-CONFIG
status: active
source_path: "packages/factory-core/src/factory_core/config/schema.py"
domain: DOM-ORCHESTRATION
---
# Component: Open Factory Spec v0.1 Schema Models

## Responsibility
Defines strict (`extra="forbid"`) Pydantic v2 models covering runtime factory configuration (including `HoldoutSuiteConfig` strictly excluding `allow_unsafe_host_exec`), default `protected_paths` and `allowed_egress_hosts`, env-var-only secret allowlist helpers (`parse_allowed_secret_envs`, `validate_secret_env_name` separating repo forge secrets from sandbox secrets), concurrency ceiling helpers (`parse_concurrency_ceiling`, `validate_concurrency_limit`), and the unified sandbox environment denylist (`is_forbidden_sandbox_env_key`, `validate_sandbox_env_key`).

## Public Surface
- `DEFAULT_ALLOWED_EGRESS_HOSTS`
- `DEFAULT_PROTECTED_PATHS`
- `FORBIDDEN_SANDBOX_ENV_KEYS`
- `FORBIDDEN_SANDBOX_ENV_PREFIXES`
- `FORBIDDEN_SANDBOX_ENV_SUFFIXES`
- `is_forbidden_sandbox_env_key`
- `parse_allowed_secret_envs`
- `parse_concurrency_ceiling`
- `validate_concurrency_limit`
- `validate_sandbox_env_key`
- `validate_secret_env_name`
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
