---
type: delta/mutation
id: DLT-FORGE-CREDENTIAL-PROFILES-ADD-REUSABLE-FORGE-CREDENTIAL-E9DA
title: "Add Reusable Forge Credential Profiles, GitHub App Auto-Discovery, and Least-Privilege Webhook Token"
status: applied
intent:
  kind: feature
  motivation: "Let operators define reusable non-secret GitHub/GitLab PAT and GitHub App credential profiles referenced by both repos and discovery_sources, enable GitHub App Org auto-discovery, isolate webhook provisioning behind least-privilege webhook_token_env, and expose full credential profile and GitHub App editing in the Web Console while keeping 100% backward compatibility with inline token_env and github_app_* fields."
mutations:
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Remove outdated 'no GitHub Org / GitLab Group auto-discovery or GitHub App auth yet' non-goal phrase from eidos/system.md."
    expect:
      body:
        not_contains:
          - "no GitHub Org / GitLab Group auto-discovery or GitHub App auth yet"
  - operation: modify
    target: CMP-DB-ENGINE
    details: "Add ForgeCredentialRecord, CredentialAuthKind, CredentialInUseError, credential validators, forge_credential_to_record, and optional credential_profile_id / webhook_token_env fields on RepoRecord, RepoUpsertInput, DiscoverySourceRecord, and DiscoverySourceUpsertInput."
    expect:
      body:
        contains:
          - "ForgeCredentialRecord"
          - "forge_credential_to_record"
  - operation: modify
    target: CMP-SECURITY-GUARDS
    details: "Add validate_forge_credential_profile and validate_auth_profile_exclusivity helpers enforcing forge match, PAT vs GitHub App XOR, and mutual exclusivity with credential_profile_id."
    expect:
      body:
        contains:
          - "validate_forge_credential_profile"
          - "validate_auth_profile_exclusivity"
  - operation: modify
    target: CMP-API-INDEX-DB
    details: "Add ForgeCredential SQLModel table and Alembic revision 0006_forge_credentials.py adding forge_credentials, repos.credential_profile_id, discovery_sources.credential_profile_id, and discovery_sources.webhook_token_env with ON DELETE RESTRICT FKs and strict CHECK constraints."
    expect:
      body:
        contains:
          - "ForgeCredential"
          - "0006_forge_credentials.py"
  - operation: modify
    target: CMP-API-INDEX-REPOSITORY
    details: "Extend ApiIndexRepository and PostgresApiIndexRepository with forge_credentials CRUD, reference counts, CredentialInUseError (23503), and credential_profile_id / webhook_token_env support on repos and discovery_sources."
    expect:
      body:
        contains:
          - "forge_credentials"
          - "CredentialInUseError"
  - operation: modify
    target: CMP-API-INDEX-APP
    details: "Add /v1/admin/credentials CRUD endpoints, ForgeCredentialCreateRequest, ForgeCredentialUpdateRequest, serialize_forge_credential, repo/discovery credential_profile_id + webhook_token_env validation, and client GET /v1/repos credential isolation."
    expect:
      body:
        contains:
          - "ForgeCredentialCreateRequest"
          - "serialize_forge_credential"
  - operation: modify
    target: CTR-API-INDEX
    details: "Bump CTR-API-INDEX to 1.2.0 and document /v1/admin/credentials CRUD, credential_profile_id/name, auth_mode, and webhook_token_env."
    expect:
      frontmatter:
        version: "1.2.0"
      body:
        contains:
          - "/v1/admin/credentials"
          - "webhook_token_env"
  - operation: modify
    target: CMP-WORKER-INDEXER-DB
    details: "Exclude forge_credentials in worker-indexer alembic env.py, add explicitly typed FORGE_CREDENTIALS_TABLE, and add credential_profile_id / webhook_token_env columns to REPOS_TABLE and DISCOVERY_SOURCES_TABLE."
    expect:
      body:
        contains:
          - "FORGE_CREDENTIALS_TABLE"
          - "forge_credentials"
  - operation: modify
    target: CMP-WORKER-INDEXER-REPOSITORY
    details: "Add get_forge_credential and propagate credential_profile_id safely in upsert_discovered_repo while preserving manual overrides and mutual exclusivity."
    expect:
      body:
        contains:
          - "get_forge_credential"
          - "credential_profile_id"
  - operation: modify
    target: CMP-INDEXER-PIPELINE
    details: "Resolve reusable ForgeCredentialRecord (PAT or GitHub App with api_base_url) in MirrorCache and IncrementalSnapshotBuilder."
    expect:
      body:
        contains:
          - "credential_profile"
  - operation: modify
    target: CMP-INDEXER-DAEMON
    details: "Resolve credential profiles in RepoPoller and DiscoveryRunner (GitHub App installation token auto-discovery via GitHubAppTokenManager, least-privilege webhook_token_env, and redact_secrets scrubbing)."
    expect:
      body:
        contains:
          - "webhook_token_env"
          - "GitHubAppTokenManager"
  - operation: modify
    target: CNT-WEB-CONSOLE
    details: "Add /settings?tab=credentials CRUD UI, 4-mode auth editor in RepoEditorSheet, Discovery Source credential_profile_id + webhook_token_env controls, and bulk-import.ts credential_profile_id validation."
    expect:
      body:
        contains:
          - "credentials"
          - "webhook_token_env"
  - operation: modify
    target: CAP-OPERATOR-WEB-CONSOLE
    details: "Bump CAP-OPERATOR-WEB-CONSOLE to 1.2.0 and bind INV-API-FORGE-CREDENTIALS-ISOLATION."
    expect:
      frontmatter:
        version: "1.2.0"
        technical.invariants.id:
          - "INV-API-FORGE-CREDENTIALS-ISOLATION"
      body:
        contains:
          - "INV-API-FORGE-CREDENTIALS-ISOLATION"
  - operation: modify
    target: CAP-DISTRIBUTED-INDEXING
    details: "Bump CAP-DISTRIBUTED-INDEXING to 1.2.0 and bind INV-DISCOVERY-GITHUB-APP-AND-CRED-PROFILES."
    expect:
      frontmatter:
        version: "1.2.0"
        technical.invariants.id:
          - "INV-DISCOVERY-GITHUB-APP-AND-CRED-PROFILES"
      body:
        contains:
          - "INV-DISCOVERY-GITHUB-APP-AND-CRED-PROFILES"
  - operation: add
    target: INV-API-FORGE-CREDENTIALS-ISOLATION
    details: "Enforce non-secret forge_credentials CRUD, ON DELETE RESTRICT (409), forge matching, mutual exclusivity with inline auth, and zero credential exposure on GET /v1/repos."
    expect:
      frontmatter:
        rule: "forge_credentials"
        test_binding: "apps/api-index/tests/test_credentials_api.py::test_forge_credentials_crud_isolation_exclusivity_and_restrict"
  - operation: add
    target: INV-DISCOVERY-GITHUB-APP-AND-CRED-PROFILES
    details: "Enforce GitHub App and PAT credential profile resolution in DiscoveryRunner, least-privilege webhook_token_env selection without fallback when misconfigured, safe propagation to newly discovered repos, and token/JWT/PEM redaction."
    expect:
      frontmatter:
        rule: "webhook_token_env"
        test_binding: "apps/worker-indexer/tests/test_discovery.py::test_discovery_github_app_credential_profile_and_webhook_token"
vcs:
  branch: feat/forge-credentials-profiles
  base_commit: d46245d12b4acd3d1c937c599f4d5978f5aa029e
---
# SpecDelta: Add Reusable Forge Credential Profiles, GitHub App Auto-Discovery, and Least-Privilege Webhook Token

## Problem Statement
Operators configuring 100+ repositories or GitHub/GitLab auto-discovery sources currently have to repeat inline `token_env` or `github_app_*` fields per repository, cannot authenticate GitHub Org auto-discovery with GitHub Apps, cannot isolate webhook provisioning permissions behind a dedicated `webhook_token_env`, and cannot manage GitHub App auth directly in the Web Console.

## Proposed Specification Changes
- Introduce api-index-owned `forge_credentials` table (`0006_forge_credentials.py`) storing non-secret PAT env-var refs and GitHub App installation metadata with strict CHECK constraints, zero raw secrets/PEMs, and `ON DELETE RESTRICT` FKs from `repos.credential_profile_id` and `discovery_sources.credential_profile_id`.
- Add nullable `discovery_sources.webhook_token_env` for least-privilege push webhook provisioning.
- Expose admin-only audited CRUD endpoints under `/v1/admin/credentials` (`CTR-API-INDEX` `1.2.0`), extend admin repo and discovery-source payloads with `credential_profile_id`, `credential_profile_name`, `auth_mode`, and `webhook_token_env`, and keep client `GET /v1/repos` 100% free of credential fields.
- Resolve `credential_profile_id` across `MirrorCache`, `IncrementalSnapshotBuilder`, `RepoPoller`, and `DiscoveryRunner` (wiring `GitHubAppTokenManager` for GitHub App auto-discovery and redacting all tokens/JWTs/PEMs).
- Add Web Console `/settings?tab=credentials` editor, 4-mode auth selector in `RepoEditorSheet`, discovery-source profile + `webhook_token_env` fields, and `bulk-import.ts` `credential_profile_id` validation.
- Remove outdated non-goal text in `eidos/system.md:57`.

## Non-Goals
- Storing raw tokens, webhook secrets, or PEM private keys in PostgreSQL.
- Adding inline `github_app_*` columns directly on `discovery_sources` (GitHub App auto-discovery uses reusable `forge_credentials` profiles).
- Modifying `svc-embed` or breaking backward compatibility with existing per-repo `token_env` / `github_app_*` fields.

## Implementation Plan
1. **`packages/factory-core`**: Update `db/types.py`, `db/engine.py`, `db/__init__.py`, `security/github_app.py`, and `security/__init__.py` (`CMP-DB-ENGINE`, `CMP-SECURITY-GUARDS`; `CNT-FACTORY-DB` and `CNT-FACTORY-SECURITY` covered via child components).
2. **`apps/api-index`**: Add `ForgeCredential` model and `0006_forge_credentials.py` (`CMP-API-INDEX-DB`), extend repository protocol & Postgres implementation (`CMP-API-INDEX-REPOSITORY`), add `/v1/admin/credentials` routes, schemas, and serialization (`CMP-API-INDEX-APP`), and sync `apps/api-index/openapi.yaml` + `CTR-API-INDEX` (`CNT-API-INDEX` covered via child components).
3. **`apps/worker-indexer`**: Exclude `forge_credentials` in `alembic/migrations/env.py`, add explicitly typed `FORGE_CREDENTIALS_TABLE` + new columns on `REPOS_TABLE` / `DISCOVERY_SOURCES_TABLE` (`CMP-WORKER-INDEXER-DB`), add `get_forge_credential` and safe `upsert_discovered_repo` propagation (`CMP-WORKER-INDEXER-REPOSITORY`), resolve credential profiles in `mirror_cache.py` / `builder.py` (`CMP-INDEXER-PIPELINE`), and wire `GitHubAppTokenManager`, `credential_profile_id`, `webhook_token_env`, and `redact_secrets` in `poller.py` / `discovery.py` / `worker.py` (`CMP-INDEXER-DAEMON`; `CNT-WORKER-INDEXER` covered via child components).
4. **`apps/web-console`**: Update `types.ts`, `api.server.ts`, `validation.ts`, `bulk-import.ts`, `routes/settings.tsx` (`?tab=credentials` + discovery sheets), and `routes/repos.tsx` (4-mode `RepoEditorSheet` + profile badge) (`CNT-WEB-CONSOLE`).
5. **Docs, Living Specs & Tests**: Update `docs/src/*.md`, `apps/*/docs/reference/index.md`, run `python docs/sync_service_docs.py`, update `eidos/` living specs & invariants (`CAP-OPERATOR-WEB-CONSOLE`, `CAP-DISTRIBUTED-INDEXING`, `SYS-EIDOS-FACTORY`), add unit + live PostgreSQL 18 tests across all 4 packages, run full verification suite, `eidos delta verify`, adversarial diff review, `eidos delta apply`, and `eidos drift --base origin/main --strict --fail-on-warnings --json`.
