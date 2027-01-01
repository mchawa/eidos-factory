---
type: delta/mutation
id: DLT-2027-001-ADD-GITHUB-545C
title: Add GitHub App Installation Token Authentication
status: applied
vcs:
  branch: feat/issue-4-github-app-auth
  base_commit: db145884925d3a95a7ad8b8773f9af3eb4b3dc4b
intent:
  kind: feature
  motivation: "Support short-lived, auto-rotated, org-scoped GitHub App installation tokens alongside existing static token_env PAT authentication without adding new PyPI dependencies or storing raw PEM private keys in PostgreSQL."
mutations:
  - operation: modify
    target: CNT-FACTORY-SECURITY
    details: "Add DEC-GITHUB-APP-STDLIB-RS256, INV-SECURITY-GITHUB-APP-NO-RAW-PEM, and GitHub App validation/redaction exports."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-GITHUB-APP-STDLIB-RS256"
        invariants.id:
          - "INV-SECURITY-GITHUB-APP-NO-RAW-PEM"
      body:
        contains:
          - "GitHubAppAuthConfig"
          - "validate_github_app_config"
          - "validate_secret_file_ref"
          - "resolve_secret_file"
  - operation: add
    target: INV-SECURITY-GITHUB-APP-NO-RAW-PEM
    details: "Bind INV-SECURITY-GITHUB-APP-NO-RAW-PEM to packages/factory-core/tests/test_github_app_security.py::test_github_app_config_pem_rejection_and_secret_file_guards."
    expect:
      frontmatter:
        rule: "raw PEM"
        test_binding: "packages/factory-core/tests/test_github_app_security.py::test_github_app_config_pem_rejection_and_secret_file_guards"
  - operation: modify
    target: CMP-SECURITY-GUARDS
    details: "Add packages/factory-core/src/factory_core/security/github_app.py and export new helpers."
    expect:
      frontmatter:
        source_path:
          - "packages/factory-core/src/factory_core/security/github_app.py"
      body:
        contains:
          - "validate_github_app_config"
          - "contains_pem_material"
  - operation: modify
    target: CNT-WORKER-INDEXER
    details: "Expose GitHubAppTokenManager, RS256 signing, and secret-file validation integration."
    expect:
      body:
        contains:
          - "GitHubAppTokenManager"
          - "sign_rs256_jwt"
  - operation: modify
    target: CMP-INDEXER-PIPELINE
    details: "Add apps/worker-indexer/src/worker_indexer/services/github_app.py and document MirrorCache integration."
    expect:
      frontmatter:
        source_path:
          - "apps/worker-indexer/src/worker_indexer/services/github_app.py"
      body:
        contains:
          - "GitHubAppTokenManager"
          - "parse_rsa_private_key_pem"
  - operation: modify
    target: CMP-API-INDEX-DB
    details: "Add nullable github_app_* columns and consistency CHECK constraints via Alembic revision 0002_add_github_app_auth.py."
    expect:
      body:
        contains:
          - "0002_add_github_app_auth.py"
          - "github_app_*"
  - operation: modify
    target: CTR-API-INDEX
    details: "Bump CTR-API-INDEX to 1.1.0 with GitHub App reference fields on /v1/admin/repos and explicit client omission."
    expect:
      frontmatter:
        version: "1.1.0"
      body:
        contains:
          - "RepoUpdateRequest"
          - "github_app_*"
  - operation: modify
    target: CAP-DISTRIBUTED-INDEXING
    details: "Bump CAP-DISTRIBUTED-INDEXING to 1.1.0 and add INV-INDEXER-GITHUB-APP-TOKEN-AUTH."
    expect:
      frontmatter:
        version: "1.1.0"
        technical.invariants.id:
          - "INV-INDEXER-GITHUB-APP-TOKEN-AUTH"
      body:
        contains:
          - "INV-INDEXER-GITHUB-APP-TOKEN-AUTH"
  - operation: add
    target: INV-INDEXER-GITHUB-APP-TOKEN-AUTH
    details: "Bind INV-INDEXER-GITHUB-APP-TOKEN-AUTH to apps/worker-indexer/tests/test_github_app.py::test_github_app_token_cache_refresh_redaction_and_git_askpass."
    expect:
      frontmatter:
        rule: "RS256 JWT"
        test_binding: "apps/worker-indexer/tests/test_github_app.py::test_github_app_token_cache_refresh_redaction_and_git_askpass"
---
# SpecDelta: Add GitHub App Installation Token Authentication

## Problem Statement
Static GitHub PATs (`GITHUB_TOKEN`) are long-lived, difficult to scope across organizations, and require manual rotation. `eidos-factory` needs GitHub App installation token support with strict secret isolation (zero raw PEMs in PostgreSQL or API responses), proactive expiry refresh, and full backward compatibility with existing `token_env` PAT repositories.

## Non-Goals
- Storing encrypted PEM keys in PostgreSQL or introducing KMS/Vault SDKs.
- Adding `cryptography` or `PyJWT` dependencies to `uv.lock`.
- Modifying `apps/web-console` UI or adding a separate `github_app_profiles` CRUD table.
- Changing GitLab or `bare_git` authentication mechanisms.

## Proposed Specification Changes
- Extend `CNT-FACTORY-SECURITY` / `CMP-SECURITY-GUARDS` with `packages/factory-core/src/factory_core/security/github_app.py`, `contains_pem_material`, `redact_secrets`, `DEC-GITHUB-APP-STDLIB-RS256`, and `INV-SECURITY-GITHUB-APP-NO-RAW-PEM`.
- Add 4 nullable `github_app_*` columns + 3 CHECK constraints to `repos` (`CMP-API-INDEX-DB`, Alembic revision `0002_add_github_app_auth.py`), and update `CTR-API-INDEX` (`1.1.0`, `apps/api-index/openapi.yaml`) while keeping `GET /v1/repos` free of internal credential refs.
- Add pure-stdlib RS256 JWT signing and thread-safe per-installation caching in `apps/worker-indexer/src/worker_indexer/services/github_app.py`, integrated into `MirrorCache` (`CMP-INDEXER-PIPELINE`, `CNT-WORKER-INDEXER`) and `CAP-DISTRIBUTED-INDEXING` (`1.1.0`, `INV-INDEXER-GITHUB-APP-TOKEN-AUTH`).

## Implementation Plan
1. `packages/factory-core/src/factory_core/security/guards.py` — add `contains_pem_material`, `redact_secrets`, and PEM rejection inside `validate_secret_env_ref` (covered via `CMP-SECURITY-GUARDS`).
2. `packages/factory-core/src/factory_core/security/github_app.py` & `packages/factory-core/src/factory_core/security/__init__.py` — shared `GitHubAppAuthConfig`, `validate_secret_file_ref`, `resolve_secret_file` (kubelet `..data` symlink-safe within allowed dirs), `resolve_pem_secret_env`, `validate_github_app_config`, and `github_api_base_url` (covered via `CMP-SECURITY-GUARDS` / `CNT-FACTORY-SECURITY`).
3. `packages/factory-core/src/factory_core/db/types.py` — add 4 optional `github_app_*` fields with `None` defaults to `RepoRecord` and `RepoUpsertInput` (body-only; no spec mutation).
4. `apps/api-index/src/api_index/db/models.py` & `apps/api-index/alembic/migrations/versions/0002_add_github_app_auth.py` — add `github_app_*` columns and CHECK constraints (`repos_github_app_config_check`) (covered via `CMP-API-INDEX-DB`).
5. `apps/api-index/src/api_index/config/settings.py`, `api/app.py`, `api/schemas.py`, `api/routes_admin.py`, `repositories/{protocol,postgres}.py`, `openapi.yaml` — validate/persist/serialize non-secret refs with `ALLOWED_SECRET_FILE_DIRS`, atomic `PATCH` merged validation, audit `auth_mode`, and OpenAPI `1.1.0` parity (covered via `CTR-API-INDEX`; `CMP-API-INDEX-APP`/`CMP-API-INDEX-REPOSITORY` unchanged public symbol surface).
6. `apps/worker-indexer/src/worker_indexer/services/github_app.py`, `mirror_cache.py`, `worker.py`, `config/settings.py`, `db/models.py`, `repositories/postgres.py`, `__init__.py`, `services/__init__.py` — pure-stdlib RS256 signer (Chaum blinding + fault self-check), per-key locked token cache with early refresh and redirect refusal, remote-only minting, race-safe single 401 retry, and `close()` on shutdown (covered via `CMP-INDEXER-PIPELINE` / `CNT-WORKER-INDEXER`; `CMP-INDEXER-DAEMON`/`CMP-WORKER-INDEXER-DB`/`CMP-WORKER-INDEXER-REPOSITORY` body-only; no spec mutation).
7. `deploy/k8s/base/{worker-indexer,secret.example,configmap}.yaml`, `deploy/compose/.env.apps.example`, `apps/{api-index,worker-indexer}/config/.env.example`, and `docs/` — document least-privilege permissions (`Contents: Read`, optional `Webhooks: Read & Write`) and optional read-only K8s Secret volume mount (`defaultMode: 0440`).
8. Verification tests: `packages/factory-core/tests/test_github_app_security.py`, `apps/worker-indexer/tests/test_github_app.py`, and updates to `apps/api-index/tests/{fakes,test_admin_api,test_migrations,test_postgres_repository}.py` and `apps/worker-indexer/tests/{fakes,test_repository_postgres}.py`.
