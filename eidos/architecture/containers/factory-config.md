---
type: tech/container
id: CNT-FACTORY-CONFIG
title: "Factory Configuration Schema & Loader"
status: active
container_type: library
runtime: "Python 3.11+ / Pydantic v2 / PyYAML"
source_path: "src/eidos_factory/config"
domain: DOM-ORCHESTRATION
tier: core

contracts:
  provides: []
  consumes: []
---
# Container: Factory Configuration Schema & Loader

## Architectural Boundary
Core library validating repository-native `factory.yaml` files against Open Factory Spec v0.1 and the `x-eidos` extension without performing network calls or storing secrets.

## Public Surface
- `FactoryConfig`
- `FactoryConfigError`
- `TemporalConfig`
- `load_factory_config`
- `load_unique_yaml_mapping`
- `parse_factory_yaml`
