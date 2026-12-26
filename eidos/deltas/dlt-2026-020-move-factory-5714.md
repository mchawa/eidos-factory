---
type: delta/mutation
id: DLT-2026-020-MOVE-FACTORY-5714
title: "Move factory configuration to PostgreSQL 18 with agents, MCPs, allocations, and Setup APIs"
status: applied
intent:
  kind: enabler
  motivation: "Replace repository-native factory.yaml, workers/, and runners/ files with PostgreSQL 18 as the single source of truth for factory settings, repos, providers, harnesses, HTTP-only MCP servers, versioned agent profiles with rollback, priority allocation rules, runtime leases, Setup Wizard APIs, and dynamic intake configuration."
decisions:
  - id: DEC-DB-CONFIG-SINGLE-SOURCE
    title: "Store Factory Configuration, Agents, MCPs, and Allocations in PostgreSQL 18"
    decision: "Retire factory.yaml, workers/, and runners/ files and store all runtime settings, repositories, providers, harnesses, HTTP-only MCP servers, versioned agent profiles, allocation rules, and runtime leases in PostgreSQL 18 with zero file import/export."
    rationale: "Enables zero-restart live operator configuration from the Console UI, atomic revision history/rollback, audit_events logging, and cross-replica LISTEN/NOTIFY fan-out without editing Git-tracked YAML files."
    rejected_alternatives:
      - option: "Keep factory.yaml as GitOps bootstrap imported on every deploy"
        reason_rejected: "Creates dual-source-of-truth drift between Git files and live UI mutations."
  - id: DEC-ENV-REF-SECRETS-NO-DB-CIPHERTEXT
    title: "Reference Environment Variable Names Only Instead of Encrypting Secrets in PostgreSQL"
    decision: "Persist only POSIX environment variable names in repos, provider_configs, and mcp_servers, optionally bounded by FACTORY_ALLOWED_SECRET_ENVS, and forbid raw keys/tokens in DB and HTTP payloads."
    rationale: "Keeps credential rotation inside Kubernetes Secrets/Vault without introducing KMS key management inside the control-plane database or exposing secret values to the browser."
    rejected_alternatives:
      - option: "Store AES-encrypted secret values in PostgreSQL columns"
        reason_rejected: "Expands database blast radius and requires operator-managed encryption keys inside console-api."
  - id: DEC-HTTP-ONLY-MCP-NO-STDIO
    title: "Restrict MCP Servers to HTTP Transports with Fail-Closed SSRF Validation"
    decision: "Allow only streamable_http and sse transports for mcp_servers; require https:// externally and explicit allow_private_host for private/cluster-internal http:// while blocking metadata, link-local, unspecified, and loopback addresses."
    rationale: "Eliminates arbitrary host/sandbox subprocess execution via stdio MCP commands and prevents SSRF toward cloud instance metadata endpoints."
    rejected_alternatives:
      - option: "Permit stdio MCP server command definitions in the UI"
        reason_rejected: "Allows arbitrary binary execution inside worker sandboxes via operator/UI config."
mutations:
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Add Alembic migration 0005 (005_db_config_agents_mcps.sql), SQLModel tables, FactoryStateStore CRUD/revision/rollback/allocation/seed operations, and compact pg_notify event coverage for config mutations."
    expect:
      body:
        contains:
          - "005_db_config_agents_mcps.sql"
          - "factory_settings"
          - "agent_profiles"
          - "mcp_servers"
          - "allocation_rules"
          - "runtime_leases"
  - operation: modify
    target: CMP-DB-MODELS
    details: "Mirror migration 0005 tables and extended Repo/WorkerRun columns in SQLModel models."
    expect:
      body:
        contains:
          - "FactorySettings"
          - "ProviderConfigRow"
          - "HarnessConfigRow"
          - "McpServer"
          - "AgentProfile"
          - "AgentProfileRevision"
          - "AgentProfileMcp"
          - "AllocationRule"
          - "RuntimeLease"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Add DB config, repo CRUD, provider/harness CRUD, agent/MCP versioned CRUD + revision rollback, allocation rule CRUD + preview matching, and idempotent seed_factory_defaults (embedding starter prompts as Python constants)."
    expect:
      body:
        contains:
          - "seed_factory_defaults"
          - "FactorySettingsRecord"
          - "AgentProfileRecord"
          - "McpServerRecord"
          - "AllocationRuleRecord"
  - operation: modify
    target: CNT-FACTORY-CONFIG
    details: "Retire YAML factory.yaml file loading (load_factory_config, parse_factory_yaml) while retaining Pydantic validation models, load_unique_yaml_mapping for SpecDelta frontmatter, and adding secret allowlist, concurrency ceiling, and default config helpers."
    expect:
      body:
        contains:
          - "parse_allowed_secret_envs"
          - "parse_concurrency_ceiling"
          - "validate_secret_env_name"
          - "validate_concurrency_limit"
        not_contains:
          - "`load_factory_config`"
          - "`parse_factory_yaml`"
  - operation: modify
    target: CMP-FACTORY-CONFIG-LOADER
    details: "Remove load_factory_config and parse_factory_yaml; keep load_unique_yaml_mapping for strict YAML 1.2.2 SpecDelta frontmatter parsing."
    expect:
      body:
        not_contains:
          - "`load_factory_config`"
          - "`parse_factory_yaml`"
  - operation: modify
    target: CMP-FACTORY-CONFIG-SCHEMA
    details: "Add DB-backed default protected paths / config builder plus secret allowlist and concurrency ceiling validation helpers alongside existing strict models."
    expect:
      body:
        contains:
          - "parse_allowed_secret_envs"
          - "parse_concurrency_ceiling"
          - "validate_secret_env_name"
          - "validate_concurrency_limit"
  - operation: modify
    target: CNT-FACTORY-CONTRACTS
    details: "Export validate_mcp_url, MCP transport/risk types, and extended TicketWorkflowInput metadata (domain_tag, labels, agent_overrides)."
    expect:
      body:
        contains:
          - "validate_mcp_url"
  - operation: modify
    target: CMP-CORE-CONTRACTS
    details: "Add stdlib-only validate_mcp_url SSRF guard (mcp.py) and extend TicketWorkflowInput with optional domain_tag, labels, and immutable tuple agent_overrides."
    expect:
      body:
        contains:
          - "validate_mcp_url"
          - "agent_overrides"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Remove config_app, config validate/show, register-repo, and standalone run subcommands; remove --config from serve-* and spec-hash; seed defaults idempotently in db-upgrade and serve-* boot; update info to report config_backend=postgresql."
    expect:
      body:
        not_contains:
          - "`config_app`"
          - "`config_validate`"
          - "`config_show`"
          - "`run_ticket`"
          - "`register_repo`"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Remove config_app, config_validate, config_show, run_ticket, and register_repo; boot serve-intake, serve-console-api, and serve-worker purely from env vars and PostgreSQL 18 (handling setup_completed=false cleanly without crash-looping)."
    expect:
      body:
        not_contains:
          - "`config_app`"
          - "`config_validate`"
          - "`config_show`"
          - "`run_ticket`"
          - "`register_repo`"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.13.0 removing config validate/show, run, register-repo, and --config flags; document config_backend=postgresql on info and cold-start behavior (subsequently bumped to 0.14.0 by DLT-2026-021-ACP-ONLY-5898)."
    expect:
      body:
        contains:
          - "config_backend"
        not_contains:
          - "--config"
          - "eidos-factory config validate"
          - "eidos-factory config show"
          - "eidos-factory register-repo"
          - "eidos-factory run "
  - operation: modify
    target: CNT-FACTORY-CONSOLE-API
    details: "Serve live PostgreSQL-backed Setup Wizard, settings, repos, providers, harnesses, HTTP-only MCPs, agents with revision history/rollback, allocation rules + preview, and utilization endpoints."
    expect:
      body:
        contains:
          - "/v1/setup/status"
          - "/v1/agents"
          - "/v1/mcps"
          - "/v1/allocations"
  - operation: modify
    target: CMP-CONSOLE-API-APP
    details: "Load dynamic DB config in create_console_api_app (preserving backwards-compatible GET /v1/config with x_eidos.protected_paths) and register Setup/CRUD/history/rollback/preview/utilization routes with audit_events and compact pg_notify emission."
    expect:
      body:
        contains:
          - "FACTORY_ALLOWED_SECRET_ENVS"
          - "FACTORY_MAX_CONCURRENCY_CEILING"
  - operation: modify
    target: CTR-FACTORY-CONSOLE-API
    details: "Bump CTR-FACTORY-CONSOLE-API to 0.3.0 adding Setup Wizard, Settings, Secrets Allowlist, Repos, Providers, Harnesses, MCPs (+ revisions/rollback), Agents (+ revisions/rollback/utilization), and Allocations (+ preview) endpoints."
    expect:
      frontmatter:
        version: "0.3.0"
      body:
        contains:
          - "/v1/setup/status"
          - "/v1/setup/complete"
          - "/v1/settings"
          - "/v1/secrets/allowed"
          - "/v1/repos"
          - "/v1/providers"
          - "/v1/harnesses"
          - "/v1/mcps"
          - "/v1/mcps/{mcp_id}/revisions"
          - "/v1/mcps/{mcp_id}/rollback"
          - "/v1/agents"
          - "/v1/agents/{agent_id}/revisions"
          - "/v1/agents/{agent_id}/rollback"
          - "/v1/agents/utilization"
          - "/v1/allocations"
          - "/v1/allocations/preview"
  - operation: modify
    target: CNT-FACTORY-INTAKE
    details: "Resolve enabled repositories, forge webhook brokers, allowed providers, and spec_approval settings dynamically from PostgreSQL instead of factory.yaml, booting cleanly when setup_completed=false."
    expect:
      body:
        contains:
          - "provider_configs"
          - "setup_completed"
  - operation: modify
    target: CMP-INTAKE-HTTP-APP
    details: "Support optional provider/model auto-resolution via allocation_rules plus domain_tag, labels, and agent_overrides on POST /v1/tickets, and dynamic per-request DB repo/broker lookup with setup_completed=false 503 guard."
    expect:
      body:
        contains:
          - "agent_overrides"
          - "domain_tag"
  - operation: modify
    target: CTR-FACTORY-INTAKE-API
    details: "Bump CTR-FACTORY-INTAKE-API to 0.5.0 documenting dynamic DB-backed repo/webhook/provider resolution and optional provider/model, domain_tag, labels, and agent_overrides on POST /v1/tickets."
    expect:
      frontmatter:
        version: "0.5.0"
      body:
        contains:
          - "provider_configs"
          - "domain_tag"
          - "agent_overrides"
          - "setup_completed"
  - operation: modify
    target: CMP-WORKFLOW-STAGE-EXECUTOR
    details: "Replace filesystem workers/<role>/worker.md loading with DB agent_profiles prompt lookup falling back to embedded starter prompt constants from seed.py (no runtime workers/ reads)."
    expect:
      body:
        contains:
          - "DEFAULT_STARTER_PROMPTS"
        not_contains:
          - "workers/<role>/worker.md"
  - operation: modify
    target: CAP-CONFIG-VALIDATION
    details: "Bump CAP-CONFIG-VALIDATION to 0.2.0 shifting to PostgreSQL-backed settings, linking DB/Contracts/Console API owners, and adding INV-DB-CONFIG-NO-RAW-SECRETS, INV-MCP-URL-SSRF-GUARD, and INV-DB-REVISION-ROLLBACK-AUDIT."
    expect:
      frontmatter:
        version: "0.2.0"
        technical.invariants.id:
          - "INV-CONFIG-DUPLICATE-KEY-REJECTION"
          - "INV-CONFIG-NO-LITERAL-SECRETS"
          - "INV-DB-CONFIG-NO-RAW-SECRETS"
          - "INV-MCP-URL-SSRF-GUARD"
          - "INV-DB-REVISION-ROLLBACK-AUDIT"
  - operation: modify
    target: INV-CONFIG-DUPLICATE-KEY-REJECTION
    details: "Rebind duplicate YAML key rejection check directly to load_unique_yaml_mapping used for SpecDelta frontmatter."
    expect:
      frontmatter:
        rule: "load_unique_yaml_mapping"
        test_binding: "packages/factory-core/tests/test_config.py::test_duplicate_yaml_keys_rejected"
  - operation: modify
    target: INV-CONFIG-NO-LITERAL-SECRETS
    details: "Validate secret references via validate_secret_env_name and FactoryConfig without factory.yaml."
    expect:
      frontmatter:
        rule: "environment variable names"
        test_binding: "packages/factory-core/tests/test_config.py::test_literal_secrets_rejected"
  - operation: add
    target: INV-DB-CONFIG-NO-RAW-SECRETS
    details: "DB config tables and Setup/CRUD APIs store and return only POSIX environment variable names (enforcing FACTORY_ALLOWED_SECRET_ENVS when set, separating repo forge secret env checks from sandbox secret denylist checks, and forbidding literal secrets)."
    expect:
      frontmatter:
        rule: "FACTORY_ALLOWED_SECRET_ENVS"
        test_binding: "apps/console-api/tests/test_db_config_api.py::test_secret_env_allowlist_and_no_raw_secrets"
  - operation: add
    target: INV-MCP-URL-SSRF-GUARD
    details: "HTTP-only MCP server URL validation requires https:// externally, allow_private_host for private/cluster-internal http://, blocks credentials/query/fragment/whitespace, and always blocks 169.254.169.254, link-local, metadata, unspecified, and loopback addresses (allow_loopback is non-settable via HTTP API)."
    expect:
      frontmatter:
        rule: "169.254.169.254"
        test_binding: "packages/factory-core/tests/test_mcp_url.py::test_validate_mcp_url_ssrf_guard"
  - operation: add
    target: INV-DB-REVISION-ROLLBACK-AUDIT
    details: "Creates, updates, and rollbacks on agent_profiles and mcp_servers increment version, record an immutable agent_profile_revisions snapshot, append audit_events, and emit compact (<7000B) pg_notify('eidos_factory_events', ...) payloads."
    expect:
      frontmatter:
        rule: "agent_profile_revisions"
        test_binding: "apps/console-api/tests/test_db_config_api.py::test_agent_and_mcp_revision_rollback_audit"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Reflect PostgreSQL 18 as single source of truth instead of factory.yaml, workers/, and runners/."
    expect:
      body:
        not_contains:
          - "factory.yaml"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Update architecture narrative and deployment references for zero-file DB-backed control-plane boot."
    expect:
      body:
        not_contains:
          - "factory.yaml"
  - operation: modify
    target: DOM-ORCHESTRATION
    details: "Replace factory.yaml wording with PostgreSQL 18 dynamic configuration."
    expect:
      body:
        not_contains:
          - "factory.yaml"
  - operation: modify
    target: PER-FACTORY-OPERATOR
    details: "Update operator persona to reflect DB/UI-managed configuration instead of factory.yaml."
    expect:
      body:
        not_contains:
          - "factory.yaml"
  - operation: modify
    target: SCR-AUDIT-CONFIG
    details: "Update audit/config screen spec to reflect PostgreSQL-backed sanitized configuration view (UI overhaul in Delta 3)."
    expect:
      body:
        not_contains:
          - "factory.yaml"
vcs:
  branch: main
  base_commit: 7316df78c603e61a754882df4db0fbf50c28d002
tombstone:
  search_tokens:
    - "load_factory_config"
    - "parse_factory_yaml"
    - "config_app"
    - "config_validate"
    - "config_show"
    - "def run_ticket("
    - "eidos-factory register-repo"
    - "eidos-factory config validate"
    - "eidos-factory config show"
    - "eidos-factory run "
    - "eidos-factory-yaml"
    - "workers/triage/worker.md"
    - "workers/researcher/worker.md"
    - "workers/planner/worker.md"
    - "workers/builder/worker.md"
    - "workers/reviewer/worker.md"
    - "runners/k8s-gvisor-small.yaml"
  allowed_reasons:
    - path: "eidos/deltas/"
      reason: "Historical SpecDelta records"
    - path: "eidos/memory/"
      reason: "Historical operational memory records"
---
# SpecDelta: Move factory configuration to PostgreSQL 18 with agents, MCPs, allocations, and Setup APIs

## Problem Statement
Operators currently edit Git-tracked `factory.yaml`, `workers/*/worker.md`, and `runners/*.yaml` files and restart pods to add repositories, change providers or concurrency caps, tune agent prompts, or allocate agents. There is no first-class database model for harnesses, HTTP-only MCP servers, per-agent tool allowlists, versioned prompt/MCP revision history with rollback, priority allocation rules, or cross-replica runtime concurrency leases.

## Proposed Specification Changes
1. **PostgreSQL 18 Schema `0005` (`005_db_config_agents_mcps.sql` + `0005_db_config_agents_mcps.py`)**:
   - Add `factory_settings` (singleton row `id=1`), `provider_configs`, `harness_configs`, `mcp_servers`, `agent_profiles` (nullable `provider_name`/`model` until Setup Wizard completes), `agent_profile_revisions` (immutable snapshots for `agent_profile` and `mcp_server`), `agent_profile_mcps` (`allowed_tools TEXT[] NOT NULL DEFAULT '{}'`, deny-by-default), `allocation_rules`, and `runtime_leases`.
   - Extend `repos` with `enabled`, `clone_url`, `token_env`, `webhook_secret_env`, and `api_base_url`.
   - Extend `worker_runs` with `agent_profile_id`, `agent_version`, and `mcp_snapshot` JSONB.
   - Add idempotent `seed_factory_defaults` in `packages/factory-core/src/factory_core/db/seed.py` embedding starter prompts verbatim as Python string constants (zero runtime reads of `workers/`) and seeding default `protected_paths` (excluding `factory.yaml`, `workers/**`, `runners/**`, preserving `**/Dockerfile`, `**/Dockerfile.*`, `.dockerignore`, `deploy/**`, `.devcontainer/**`, `eidos/policies/**`, `eidos/eidos.yaml`, `.github/**`, `.gitlab-ci.*`, `.gitattributes`, `CODEOWNERS`), `spec_approval`, `merge_policy`, `allowed_egress_hosts`, `harness_configs` (`goose`, `opencode`), and starter `agent_profiles` (`triage`, `researcher`, `planner`, `builder`, `reviewer`).
2. **Retire File-Based Config & Commands**:
   - Delete `factory.yaml`, `workers/`, `runners/`, `load_factory_config`, `parse_factory_yaml`, `config_app`, `config validate`, `config show`, `register-repo`, and standalone `eidos-factory run`.
   - Remove `--config` from `serve-intake`, `serve-console-api`, `serve-worker`, and `spec-hash`; report `"config_backend": "postgresql"` in `eidos-factory info`.
   - **Cold-start (`setup_completed=false`) boot contract**:
     - `console-api`: boots cleanly with zero repos/providers (`GET /v1/setup/status` reports `setup_completed: false`; `GET /v1/config` stays backwards-compatible with `x_eidos.protected_paths` from `factory_settings`).
     - `intake`: boots cleanly with zero repos/providers (`/healthz` reports `setup_completed: false, github_enabled: false, gitlab_enabled: false`; `POST /v1/tickets` returns `503` until `setup_completed=true`; webhooks and submissions resolve repos/providers/secrets dynamically from PostgreSQL).
     - `serve-worker`: `--dry-run` emits env-driven topology JSON without DB connection; live mode waits gracefully (polling DB until `setup_completed=true` and >=1 enabled repo + provider exist) instead of crash-looping.
3. **SSRF & Secret Validation Helpers**:
   - Add stdlib-only `validate_mcp_url` in `packages/factory-core/src/factory_core/contracts/mcp.py` (`allow_loopback` is non-settable via HTTP APIs; always `False` externally; blocks DNS-rebinding-adjacent private/metadata/link-local/unspecified literals, credentials, query/fragment, and whitespace).
   - Add `parse_allowed_secret_envs`, `validate_secret_env_name` (separating sandbox-secret denylist checks from repo forge token env checks; when `FACTORY_ALLOWED_SECRET_ENVS` is unset, validates POSIX env-var names and rejects literal secrets + forbidden sandbox keys), `parse_concurrency_ceiling`, and `validate_concurrency_limit` in `packages/factory-core/src/factory_core/config/schema.py`.
   - Extend `TicketWorkflowInput` with optional `domain_tag: str | None = None`, `labels: tuple[str, ...] = ()`, and `agent_overrides: tuple[tuple[str, int], ...] = ()` (strictly immutable and `temporalio`-free).
4. **Console API (`CTR-FACTORY-CONSOLE-API` `0.3.0`) & Intake (`CTR-FACTORY-INTAKE-API` `0.5.0`)**:
   - Add Bearer-authenticated Setup Wizard, settings, secret allowlist, repos, providers, harnesses, HTTP-only MCPs (+ revisions/rollback), agents (+ revisions/rollback/utilization), and allocation rules (+ preview) endpoints.
   - Emit `audit_events` and compact ID/version `pg_notify('eidos_factory_events', ...)` (`settings_updated`, `repo_updated`, `provider_updated`, `harness_updated`, `mcp_updated`, `agent_updated`, `allocation_updated`) — never full prompt text.
   - Update `intake` to load enabled repos, forge webhook secrets, allowed providers, and `spec_approval` settings dynamically from PostgreSQL, accepting optional `provider`/`model` (auto-resolved from `allocation_rules`, returning `400` if omitted and no rule matches or `503` if `setup_completed=false`), `domain_tag`, `labels`, and `agent_overrides`.

## Non-Goals
- ACP runtime driver refactor, `OpenCodeAdapter`, `Dockerfile.sandbox` OpenCode installation, PG `runtime_leases` semaphore execution inside Temporal activities, dynamic multi-repo `serve-worker` cloning, and wired `triage` workflow stage belong to **Delta 2**.
- React Router Operator Console UI (`/setup`, `/agents`, revision rollback UI, live utilization bars, `SubmitTicketDrawer` Auto/overrides) belongs to **Delta 3**.
- Untracked proposed deltas `DLT-2026-014`, `DLT-2026-016`, and `DLT-2026-017` remain untouched (note `0005` numbering overlap with untracked `DLT-2026-017`).

## Implementation Plan
1. **Contracts & Config Schema**: Add `packages/factory-core/src/factory_core/contracts/mcp.py` and update `workflows.py`, `__init__.py` (`CMP-CORE-CONTRACTS`, `CNT-FACTORY-CONTRACTS`); update `packages/factory-core/src/factory_core/config/{schema.py,loader.py,__init__.py}` (`CMP-FACTORY-CONFIG-SCHEMA`, `CMP-FACTORY-CONFIG-LOADER`, `CNT-FACTORY-CONFIG`).
2. **DB Migration `0005`, Models, Stores & Seeder**: Add `packages/factory-core/src/factory_core/db/migrations/005_db_config_agents_mcps.sql` and `packages/factory-core/src/factory_core/db/alembic/versions/0005_db_config_agents_mcps.py`; add `packages/factory-core/src/factory_core/db/seed.py`; update `models.py`, `types.py`, `memory_store.py`, `postgres_store.py`, `repository.py`, and `__init__.py` (`CMP-DB-MODELS`, `CMP-DB-REPOSITORY`, `CNT-FACTORY-DB`).
3. **CLI & Retired Artifacts**: Remove `factory.yaml`, `workers/`, `runners/`; update `packages/factory-core/src/factory_core/cli.py` (`CMP-FACTORY-CLI-APP`, `CNT-FACTORY-CLI`, `CTR-FACTORY-CLI` `0.13.0`).
4. **Console API & Intake**: Update `apps/console-api/src/console_api/{api/app.py,api/serializers.py,api/openapi.yaml}` (`CMP-CONSOLE-API-APP`, `CNT-FACTORY-CONSOLE-API`, `CTR-FACTORY-CONSOLE-API` `0.3.0`) and `apps/intake/src/intake/{api/app.py,services/dispatcher.py,api/openapi.yaml}` (`CMP-INTAKE-HTTP-APP`, `CNT-FACTORY-INTAKE`, `CTR-FACTORY-INTAKE-API` `0.5.0`).
5. **Worker Compatibility & Deployment Manifests**: Update `apps/worker/src/worker/services/executor.py` (`CMP-WORKFLOW-STAGE-EXECUTOR`; use `DEFAULT_STARTER_PROMPTS` from `packages/factory-core/src/factory_core/db/seed.py`), Dockerfiles (`apps/intake/Dockerfile`, `apps/worker/Dockerfile`), `deploy/compose/docker-compose.yml` (preserving line 55 Temporal healthcheck fix), and `deploy/k8s/base/{console-api,intake,migrate-job,worker}.yaml` (remove `/config/factory.yaml` mounts, `eidos-factory-yaml`, and `register-repo`).
6. **Tests, Docs, Living Specs & Memory**: Update `packages/factory-core/tests/{test_config.py,test_cli.py,test_migrations.py,test_postgres_live.py,test_db_repository.py}`, `tests/{test_deploy_manifests.py,test_cross_service_breaker.py}`, `apps/console-api/tests/test_console_api.py`, `apps/worker/tests/test_executor.py`, and `apps/intake/tests/`; add `packages/factory-core/tests/test_mcp_url.py` and `apps/console-api/tests/test_db_config_api.py` covering `INV-DB-CONFIG-NO-RAW-SECRETS`, `INV-MCP-URL-SSRF-GUARD`, `INV-DB-REVISION-ROLLBACK-AUDIT`, `INV-CONFIG-DUPLICATE-KEY-REJECTION`, `INV-CONFIG-NO-LITERAL-SECRETS`, `INV-DB-ALEMBIC-MIGRATIONS`, and `INV-DEPLOY-ISOLATION`; update docs and living specs (`SYS-EIDOS-FACTORY`, `ARCH-EIDOS-FACTORY`, `DOM-ORCHESTRATION`, `PER-FACTORY-OPERATOR`, `SCR-AUDIT-CONFIG`, `CAP-CONFIG-VALIDATION`); reconcile `MEM-MONOREPO-UV-WORKSPACE-PEP-420-81B6` and `MEM-WRAP-PYTHON-M-SERVICE-ENTRYPOINTS-IN-7461` after applying.
