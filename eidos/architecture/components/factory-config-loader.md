---
type: tech/component
id: CMP-FACTORY-CONFIG-LOADER
title: "Unique-Key YAML Config Loader"
container: CNT-FACTORY-CONFIG
status: active
source_path: "packages/factory-core/src/factory_core/config/loader.py"
domain: DOM-ORCHESTRATION
---
# Component: Unique-Key YAML Config Loader

## Responsibility
Parses SpecDelta YAML frontmatter strictly via `fastyaml-rs` (YAML 1.2.2), rejecting duplicate mapping keys (`fast_yaml.lint.lint`), YAML anchors/aliases, `<<:` merge keys, multi-document streams, excessive nesting/node counts, and non-scalar keys. File-based `factory.yaml` loading has been retired in favor of PostgreSQL 18 configuration.

## Public Surface
- `FactoryConfigError`
- `load_unique_yaml_mapping`
