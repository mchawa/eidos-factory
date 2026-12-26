---
type: product/capability
id: CAP-CONFIG-VALIDATION
title: "Strict PostgreSQL Factory Configuration & Validation"
domain: DOM-GOVERNANCE
status: active
version: "0.2.0"

business:
  personas:
    - eidos/personas/factory-operator.md
  policies:
    - eidos/policies/zero-llm-sdks.md

technical:
  containers:
    - "CNT-FACTORY-CONFIG"
    - "CNT-FACTORY-CLI"
    - "CNT-FACTORY-CONTRACTS"
    - "CNT-FACTORY-DB"
    - "CNT-FACTORY-CONSOLE-API"
  components:
    - "CMP-FACTORY-CONFIG-SCHEMA"
    - "CMP-FACTORY-CONFIG-LOADER"
    - "CMP-FACTORY-CLI-APP"
    - "CMP-CORE-CONTRACTS"
    - "CMP-DB-MODELS"
    - "CMP-DB-REPOSITORY"
    - "CMP-CONSOLE-API-APP"
  contracts:
    - "CTR-FACTORY-CLI"
    - "CTR-FACTORY-CONSOLE-API"
  invariants:
    - id: INV-CONFIG-DUPLICATE-KEY-REJECTION
      rule: "load_unique_yaml_mapping must reject duplicate YAML mapping keys instead of silently overwriting earlier entries."
      test_binding: "packages/factory-core/tests/test_config.py::test_duplicate_yaml_keys_rejected"
    - id: INV-CONFIG-NO-LITERAL-SECRETS
      rule: "FactoryConfig secrets and validate_secret_env_name must accept only uppercase POSIX environment variable names and reject literal API keys or tokens."
      test_binding: "packages/factory-core/tests/test_config.py::test_literal_secrets_rejected"
    - id: INV-DB-CONFIG-NO-RAW-SECRETS
      rule: "DB config tables and Setup/CRUD APIs store and return only POSIX environment variable names, enforcing FACTORY_ALLOWED_SECRET_ENVS when set and separating repo forge credentials from sandbox secret denylist checks."
      test_binding: "apps/console-api/tests/test_db_config_api.py::test_secret_env_allowlist_and_no_raw_secrets"
    - id: INV-MCP-URL-SSRF-GUARD
      rule: "validate_mcp_url permits only streamable_http/sse transports, requires https:// externally and allow_private_host for private/cluster-internal http://, blocks credentials/query/fragment/whitespace, and always blocks 169.254.169.254, link-local, metadata, unspecified, and loopback addresses (allow_loopback non-settable via HTTP API)."
      test_binding: "packages/factory-core/tests/test_mcp_url.py::test_validate_mcp_url_ssrf_guard"
    - id: INV-DB-REVISION-ROLLBACK-AUDIT
      rule: "Creates, updates, and rollbacks on agent_profiles and mcp_servers increment version, record an immutable agent_profile_revisions snapshot, append audit_events, and emit compact (<7000B) pg_notify('eidos_factory_events', ...) payloads."
      test_binding: "apps/console-api/tests/test_db_config_api.py::test_agent_and_mcp_revision_rollback_audit"
---
# Capability: Strict PostgreSQL Factory Configuration & Validation

## Job To Be Done (JTBD)
Store all runtime settings, repositories, providers, harnesses, HTTP-only MCP servers, versioned agent profiles, and allocation rules safely in PostgreSQL 18 with fail-closed validation, env-var-only secret references, SSRF protection, concurrency ceilings, and one-click revision rollback.
