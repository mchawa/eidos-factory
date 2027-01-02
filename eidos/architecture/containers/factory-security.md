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

decisions:
  - id: DEC-GITHUB-APP-STDLIB-RS256
    title: "Validate GitHub App Refs in factory-core and Sign RS256 JWTs in Pure Stdlib"
    decision: "Store only non-secret GitHub App metadata (app_id, installation_id) plus an env-var or allowed-directory secret-file reference on repos (shared via GitHubAppAuthConfig), validate PEM rejection and symlink-safe secret-file containment in factory_core.security.github_app, and sign RS256 App JWTs in worker-indexer using pure-stdlib ASN.1 DER parsing and RSA PKCS#1 v1.5 with Chaum blinding and fault self-verification (zero cryptography/PyJWT dependency)."
    rationale: "Preserves zero new PyPI dependencies, offline lockfile stability, and minimal worker Docker images (matching DEC-STORAGE-HTTPX-SIGV4-PATH-STYLE), prevents raw PEM persistence in PostgreSQL or API responses, and permits kubelet atomic '..data' symlinks strictly within ALLOWED_SECRET_FILE_DIRS."
    rejected_alternatives:
      - option: "Add cryptography or PyJWT to uv.lock"
        reason_rejected: "Expands supply-chain surface and mutates workspace lockfiles/offline Docker builds for a single RS256 signing operation executed roughly once per hour per installation."
      - option: "Reject all symlinks unconditionally in resolve_secret_file"
        reason_rejected: "Breaks Kubernetes Secret volume atomic rotation, which relies on kubelet '..data' symlinks pointing inside the mounted secret directory."
      - option: "Store encrypted PEM private keys in PostgreSQL"
        reason_rejected: "Introduces KMS/key-wrapping operational overhead and expands database blast radius when mounted Secret files/env refs already isolate key material to worker-indexer."

invariants:
  - id: INV-SECURITY-GITHUB-APP-NO-RAW-PEM
    rule: "GitHub App credential profiles must reject raw PEM headers/material across all env/file validators, enforce forge='github', mutual exclusion with token_env, positive non-bool IDs, and env-vs-file XOR, and restrict secret-file refs to regular non-world-writable UTF-8 files (<=64 KiB) resolving strictly inside ALLOWED_SECRET_FILE_DIRS (permitting kubelet '..data' symlinks inside the root while blocking traversal and escapes)."
    test_binding: "packages/factory-core/tests/test_github_app_security.py::test_github_app_config_pem_rejection_and_secret_file_guards"
---
# Container: SSRF Clone URL, Secret-Env & Redaction Security Library

## Architectural Boundary
Core-tier pure-stdlib shared security library (`packages/factory-core/src/factory_core/security`, re-exported via `packages/factory-core/src/factory_core/security/__init__.py`, included in base `eidos-factory-core` with zero DB dependencies) consumed by both `CNT-API-INDEX` and `CNT-WORKER-INDEXER`. Provides SSRF-hardened `validate_clone_url` (HTTPS-only by default, blocking `file://`/local paths over HTTP plus cloud metadata hosts and subdomains, RFC 2765 SIIT `::ffff:0:0:0/96`, IPv4 broadcast `255.255.255.255`, CGNAT `100.64.0.0/10`, `fec0::/10`, mixed Teredo IPv6, and loopback addresses), `validate_secret_env_ref` / `resolve_secret_env` enforcing the built-in control-plane/cloud/proxy secret denylist (`DEFAULT_FORBIDDEN_SECRET_ENVS`, `FORBIDDEN_SECRET_ENV_PREFIXES`) plus optional `ALLOWED_SECRET_ENVS`, GitHub App and reusable credential profile validation (`GitHubAppAuthConfig`, `validate_github_app_config`, `validate_forge_credential_profile`, `validate_auth_profile_exclusivity`, `validate_secret_file_ref`, `resolve_pem_secret_env`, `resolve_secret_file`, `github_api_base_url`), PEM marker detection (`contains_pem_material`), repository slug/branch/glob validators, and `redact_secret` / `redact_secrets` (including `ghr_` refresh tokens and truncated PEM private key headers).

## Public Surface
- `DEFAULT_ALLOWED_SECRET_FILE_DIRS`
- `DEFAULT_FORBIDDEN_SECRET_ENVS`
- `FORBIDDEN_SECRET_ENV_NAMES`
- `FORBIDDEN_SECRET_ENV_PREFIXES`
- `INT64_MAX`
- `MAX_PRIVATE_KEY_BYTES`
- `MAX_TRACKED_BRANCHES`
- `MIN_RSA_KEY_BITS`
- `GitHubAppAuthConfig`
- `contains_pem_material`
- `default_clone_url_for_repo`
- `github_api_base_url`
- `match_branch_pattern`
- `match_tracked_branches`
- `normalize_github_api_base_url`
- `normalize_pem_text`
- `parse_allowed_secret_envs`
- `parse_allowed_secret_file_dirs`
- `redact_secret`
- `redact_secrets`
- `resolve_pem_secret_env`
- `resolve_secret_env`
- `resolve_secret_file`
- `url_origin`
- `validate_api_base_origin_match`
- `validate_auth_profile_exclusivity`
- `validate_branch_name`
- `validate_branch_pattern`
- `validate_clone_url`
- `validate_forge_credential_profile`
- `validate_github_app_config`
- `validate_repo_slug`
- `validate_secret_env_ref`
- `validate_secret_file_ref`
- `validate_tracked_branches`
