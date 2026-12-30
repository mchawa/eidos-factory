---
type: tech/container
id: CNT-FACTORY-SECURITY
title: "SSRF Clone URL, Secret-Env & Redaction Security Library"
status: active
container_type: library
runtime: "Python 3.14 / ipaddress / stdlib"
source_path: "packages/factory-core/src/factory_core/security"
domain: DOM-REMOTE-INDEXING
tier: core

contracts:
  provides: []
  consumes: []
---
# Container: SSRF Clone URL, Secret-Env & Redaction Security Library

## Architectural Boundary
Core-tier pure-stdlib shared security library (`packages/factory-core/src/factory_core/security`, included in base `eidos-factory-core` with zero DB dependencies) consumed by both `CNT-API-INDEX` and `CNT-WORKER-INDEXER`. Provides SSRF-hardened `validate_clone_url` (HTTPS-only by default, blocking `file://`/local paths over HTTP plus cloud metadata, CGNAT `100.64.0.0/10`, `fec0::/10`, mixed Teredo IPv6, and loopback addresses), `validate_secret_env_ref` / `resolve_secret_env` enforcing the built-in control-plane secret denylist (`DEFAULT_FORBIDDEN_SECRET_ENVS`) plus optional `ALLOWED_SECRET_ENVS`, repository slug/branch validators, and `redact_secret`.

## Public Surface
- `DEFAULT_FORBIDDEN_SECRET_ENVS`
- `FORBIDDEN_SECRET_ENV_NAMES`
- `FORBIDDEN_SECRET_ENV_PREFIXES`
- `default_clone_url_for_repo`
- `parse_allowed_secret_envs`
- `redact_secret`
- `resolve_secret_env`
- `validate_branch_name`
- `validate_clone_url`
- `validate_repo_slug`
- `validate_secret_env_ref`
