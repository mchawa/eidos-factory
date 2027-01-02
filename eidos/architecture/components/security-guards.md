---
type: tech/component
id: CMP-SECURITY-GUARDS
title: "SSRF URL Validator, Secret-Env Guard & Redactor"
container: CNT-FACTORY-SECURITY
status: active
source_path:
  - "packages/factory-core/src/factory_core/security/guards.py"
  - "packages/factory-core/src/factory_core/security/github_app.py"
domain: DOM-REMOTE-INDEXING
---
# Component: SSRF URL Validator, Secret-Env Guard & Redactor

## Responsibility
Implements fail-closed SSRF clone URL validation (`validate_clone_url`, unconditionally blocking RFC 2765 SIIT `::ffff:0:0:0/96`, cloud metadata hosts and subdomains `*.metadata.google.internal`/`*.metadata.goog`/`*.metadata.azure.com`/`*.metadata.ec2.internal`/`*.instance-data*`, and IPv4 broadcast `255.255.255.255` even under `allow_private_host=True`, plus CGNAT `100.64.0.0/10`, deprecated site-local `fec0::/10`, mixed Teredo IPv6, IMDSv2, loopback, and rejecting `file://`/local paths unless explicitly opted in for unit tests), secret environment variable allowlist/denylist guards (`validate_secret_env_ref`, `parse_allowed_secret_envs`, `resolve_secret_env`, blocking control-plane/cloud/proxy secrets including `PORTAL_SIGNING_SECRET`, `EMBED_UPSTREAM_API_KEY`, and prefixes `PORTAL_`, `EMBED_`, `AWS_`, `GOOGLE_`, `AZURE_`, `PG`, `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, `ALL_PROXY`, `API_INDEX_`, `CONSOLE_`, `ADMIN_`), reusable Forge credential profile and exclusivity validation (`validate_forge_credential_profile`, `validate_auth_profile_exclusivity`), GitHub App credential validation and symlink-safe secret-file resolution (`GitHubAppAuthConfig`, `validate_github_app_config`, `validate_secret_file_ref`, `parse_allowed_secret_file_dirs`, `resolve_pem_secret_env`, `resolve_secret_file`, `github_api_base_url`, `normalize_pem_text`, `contains_pem_material`), Git ref/slug validators (`validate_branch_name`, `validate_repo_slug`, `default_clone_url_for_repo`), case-sensitive printable-ASCII (`0x21..0x7E`), per-segment (`.`, `.lock`, `]`) validated, slash-aware `O(|B|*|P|)` NFA ReDoS-safe branch pattern validation and glob matching (`MAX_TRACKED_BRANCHES`, `validate_branch_pattern`, `validate_tracked_branches`, `match_branch_pattern`, `match_tracked_branches`), and raw/URL-encoded credential scrubbing (`redact_secret`, `redact_secrets` covering `gh[spour]_`, `github_pat_`, `glpat-`, and full/escaped/truncated PEM private key blocks).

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
