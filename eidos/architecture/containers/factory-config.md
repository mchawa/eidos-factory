---
type: tech/container
id: CNT-FACTORY-CONFIG
title: "Factory Configuration Schema & Loader"
status: active
container_type: library
runtime: "Python 3.14 / Pydantic v2 / fastyaml-rs"
source_path: "packages/factory-core/src/factory_core/config"
domain: DOM-ORCHESTRATION
tier: core

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-CONFIG-FASTYAML-LINT
    title: "Use fastyaml-rs with Lint Duplicate-Key Rejection and Single-Document Enforcement"
    decision: "Parse YAML 1.2.2 configuration via fastyaml-rs (MIT OR Apache-2.0), running fast_yaml.lint.lint first to reject duplicate-key diagnostics and enforcing a single mapping document via fast_yaml.safe_load_all."
    rationale: "Matches mchawa/eidos's Rust-backed YAML parser, eliminates PyYAML, avoids YAML 1.1 boolean surprises (yes/no/on/off stay strings), and preserves fail-closed duplicate-key and non-scalar-key rejection."
    rejected_alternatives:
      - option: "Retain PyYAML SafeLoader subclass"
        reason_rejected: "Slower pure-Python/YAML 1.1 parser that diverges from mchawa/eidos's fastyaml-rs dependency."
---
# Container: Factory Configuration Schema & Loader

## Architectural Boundary
Core library defining strict Pydantic v2 configuration models (`FactoryConfig`, `HoldoutSuiteConfig`, `TemporalConfig`), default protected paths (`DEFAULT_PROTECTED_PATHS`), `FACTORY_ALLOWED_SECRET_ENVS` / `FACTORY_MAX_CONCURRENCY_CEILING` validation helpers, and `load_unique_yaml_mapping` (`fastyaml-rs`, YAML 1.2.2) for SpecDelta frontmatter parsing without reading `factory.yaml` from disk.

## Public Surface
- `DEFAULT_ALLOWED_EGRESS_HOSTS`
- `DEFAULT_PROTECTED_PATHS`
- `FactoryConfig`
- `FactoryConfigError`
- `HoldoutSuiteConfig`
- `TemporalConfig`
- `is_forbidden_sandbox_env_key`
- `load_unique_yaml_mapping`
- `parse_allowed_secret_envs`
- `parse_concurrency_ceiling`
- `validate_concurrency_limit`
- `validate_sandbox_env_key`
- `validate_secret_env_name`
