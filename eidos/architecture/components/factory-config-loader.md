---
type: tech/component
id: CMP-FACTORY-CONFIG-LOADER
title: "Unique-Key YAML Config Loader"
container: CNT-FACTORY-CONFIG
status: active
source_path: "src/eidos_factory/config/loader.py"
domain: DOM-ORCHESTRATION
---
# Component: Unique-Key YAML Config Loader

## Responsibility
Parses `factory.yaml` using a custom `yaml.SafeLoader` subclass that rejects duplicate mapping keys and non-scalar keys before validating against `FactoryConfig`.

## Public Surface
- `FactoryConfigError`
- `load_unique_yaml_mapping`
- `parse_factory_yaml`
- `load_factory_config`
