---
type: product/capability
id: CAP-CONFIG-VALIDATION
title: "Strict Factory Configuration Validation"
domain: DOM-GOVERNANCE
status: active
version: "0.1.0"

business:
  personas:
    - eidos/personas/factory-operator.md
  policies:
    - eidos/policies/zero-llm-sdks.md

technical:
  containers:
    - "CNT-FACTORY-CONFIG"
    - "CNT-FACTORY-CLI"
  components:
    - "CMP-FACTORY-CONFIG-SCHEMA"
    - "CMP-FACTORY-CONFIG-LOADER"
    - "CMP-FACTORY-CLI-APP"
  contracts:
    - "CTR-FACTORY-CLI"
  invariants:
    - id: INV-CONFIG-DUPLICATE-KEY-REJECTION
      rule: "parse_factory_yaml must reject duplicate YAML mapping keys instead of silently overwriting earlier entries."
      test_binding: "packages/factory-core/tests/test_config.py::test_duplicate_yaml_keys_rejected"
    - id: INV-CONFIG-NO-LITERAL-SECRETS
      rule: "FactoryConfig secrets and provider apiKeyEnv fields must accept only uppercase POSIX environment variable names and reject literal API keys or tokens."
      test_binding: "packages/factory-core/tests/test_config.py::test_literal_secrets_rejected"
---
# Capability: Strict Factory Configuration Validation

## Job To Be Done (JTBD)
Catch malformed `factory.yaml` configurations, duplicate YAML keys, unknown fields, and accidentally pasted API keys before dispatching any autonomous worker.
