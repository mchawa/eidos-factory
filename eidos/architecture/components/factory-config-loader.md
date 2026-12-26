---
type: tech/component
id: CMP-FACTORY-CONFIG-LOADER
title: "Unique-Key YAML Config Loader"
container: CNT-FACTORY-CONFIG
status: active
source_path: "packages/factory-core/src/eidos_factory/config/loader.py"
domain: DOM-ORCHESTRATION
---
# Component: Unique-Key YAML Config Loader

## Responsibility
Parses `factory.yaml` and SpecDelta YAML frontmatter via `fastyaml-rs` (YAML 1.2.2), rejecting duplicate mapping keys (`fast_yaml.lint.lint`), YAML anchors/aliases, `<<:` merge keys, multi-document streams, excessive nesting/node counts, and non-scalar keys before validating against `FactoryConfig`.

## Public Surface
- `FactoryConfigError`
- `load_unique_yaml_mapping`
- `parse_factory_yaml`
- `load_factory_config`
