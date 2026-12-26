---
type: delta/mutation
id: DLT-2026-017-ADD-RECURRING-3883
title: "Add Recurring Scheduled Agent Jobs via Temporal Schedules, PostgreSQL 18, and Operator Console"
status: proposed
vcs:
  branch: main
  base_commit: "bb2e436a5041f070cebe3cfe754a20fabdd3aaa7"
intent:
  kind: feature
  motivation: "Support durable recurring agent ticket jobs driven by Temporal native Schedules and governed strictly from PostgreSQL 18 (single source of truth after DLT-2026-020 retired factory.yaml) and the Operator Console UI (/schedules), supporting Auto dispatch via allocation_rules, domain_tag/labels/agent_overrides, auto-reconciliation on serve-worker startup (with explicit sync-schedules CLI and --no-sync-schedules opt-out), while respecting delta_locks, Option 1 approval, the persistent circuit breaker, and audit_events."
mutations:
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Add Alembic revision 0007 wrapping migrations/007_scheduled_jobs.sql (scheduled_jobs table chained after 0006_remote_index_config with extensible kind='ticket', optional provider/model for Auto allocation_rules dispatch, domain_tag, labels, agent_overrides, cron/timezone/jitter/overlap_policy/skip_if_open CHECK constraints); update DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE (001 through 007) and record DEC-DB-SCHEDULED-JOBS-PG-SOURCE (with rejected_alternatives)."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE"
          - "DEC-DB-SCHEDULED-JOBS-PG-SOURCE"
      body:
        contains:
          - "007_scheduled_jobs.sql"
          - "scheduled_jobs"
  - operation: modify
    target: CMP-DB-MODELS
    details: "Add ScheduledJob SQLModel table model in packages/factory-core/src/factory_core/db/models.py mirroring migrations/007_scheduled_jobs.sql (including kind, overlap_policy, skip_if_open, optional provider/model, domain_tag, labels, agent_overrides)."
    expect:
      body:
        contains:
          - "ScheduledJob"
          - "007_scheduled_jobs.sql"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Add ScheduledJobRecord, CRUD/list/pause/enable methods, has_open_scheduled_ticket, get_latest_scheduled_ticket, get_ticket_by_external_issue, and DuplicateExternalTicketError (enforcing UNIQUE (repo_id, external_forge, external_issue_id) in BOTH InMemoryFactoryStateStore.create_ticket and PostgresFactoryStateStore.create_ticket by distinguishing constraint tickets_repo_id_external_forge_external_issue_id_key from pkey/uq_tickets_awaiting_approval_pr) across packages/factory-core/src/factory_core/db/{types,memory_store,postgres_store,repository}.py."
    expect:
      body:
        contains:
          - "ScheduledJobRecord"
          - "has_open_scheduled_ticket"
          - "get_latest_scheduled_ticket"
          - "DuplicateExternalTicketError"
  - operation: modify
    target: CNT-FACTORY-CONTRACTS
    details: "Export temporalio-free schedule workflow constants/DTOs/ID helpers (SCHEDULED_TRIGGER_WORKFLOW_NAME, ScheduledTriggerInput, temporal_schedule_id) from packages/factory-core/src/factory_core/contracts/workflows.py so worker and console-api share the exact contract with zero cross-service imports (preserving INV-ARCH-NO-CROSS-SERVICE-IMPORTS)."
    expect:
      body:
        contains:
          - "SCHEDULED_TRIGGER_WORKFLOW_NAME"
          - "ScheduledTriggerInput"
          - "temporal_schedule_id"
  - operation: modify
    target: CMP-CORE-CONTRACTS
    details: "Add temporalio-free SCHEDULED_TRIGGER_WORKFLOW_NAME, ScheduledTriggerInput, and temporal_schedule_id(repo_id, schedule_key) helper to packages/factory-core/src/factory_core/contracts/workflows.py."
    expect:
      body:
        contains:
          - "ScheduledTriggerInput"
          - "temporal_schedule_id"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Add Temporal native Schedule reconciliation and ScheduledTicketTriggerWorkflow (eagerly exporting sandbox-safe ScheduledTicketTriggerWorkflow and keeping I/O ScheduleManager/reconcile_temporal_schedules in _LAZY_EXPORTS inside apps/worker/src/worker/__init__.py); record DEC-WORKFLOWS-TEMPORAL-SCHEDULES-VIA-TICKETS and DEC-WORKFLOWS-AUTOSYNC-ON-WORKER-START (with rejected_alternatives)."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-WORKFLOWS-TEMPORAL-SCHEDULES-VIA-TICKETS"
          - "DEC-WORKFLOWS-AUTOSYNC-ON-WORKER-START"
      body:
        contains:
          - "ScheduledTicketTriggerWorkflow"
          - "reconcile_temporal_schedules"
  - operation: add
    target: CMP-WORKFLOW-SCHEDULES
    details: "Add sandbox-safe ScheduledTicketTriggerWorkflow in apps/worker/src/worker/workflows/scheduled_trigger.py and I/O ScheduleManager + reconcile_temporal_schedules helper in apps/worker/src/worker/workflows/schedules.py (reading TemporalScheduledStartTime from workflow.info().search_attributes/typed_search_attributes, pinning temporal_schedule_id='factory-schedule-{repo_id}-{schedule_key}', resolving Auto routing via allocation_rules when provider/model are omitted, inserting tickets with external_forge='schedule', and self-healing decoupled start_workflow(id='ticket-{repo_id}-{ticket_id}', id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE) on DuplicateExternalTicketError)."
    expect:
      frontmatter:
        container: "CNT-FACTORY-WORKFLOWS"
        source_path:
          - "apps/worker/src/worker/workflows/scheduled_trigger.py"
          - "apps/worker/src/worker/workflows/schedules.py"
      body:
        contains:
          - "ScheduledTicketTriggerWorkflow"
          - "ScheduledTriggerInput"
          - "reconcile_temporal_schedules"
          - "ScheduleManager"
          - "TemporalScheduledStartTime"
  - operation: modify
    target: CMP-WORKFLOW-WORKER
    details: "Register ScheduledTicketTriggerWorkflow and check_and_create_scheduled_ticket in FactoryActivities and build_workers (apps/worker/src/worker/activities/worker.py), and run idempotent DB-to-Temporal schedule reconciliation on serve-worker startup by default (controlled by --sync-schedules / --no-sync-schedules)."
    expect:
      body:
        contains:
          - "ScheduledTicketTriggerWorkflow"
          - "check_and_create_scheduled_ticket"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Export sync_schedules command in packages/factory-core/src/factory_core/cli.py (lazy-importing temporalio-backed worker.workflows.schedules with friendly ModuleNotFoundError diagnostics; cli.py is explicitly allowed under INV-ARCH-NO-CROSS-SERVICE-IMPORTS) and document it in ## Public Surface."
    expect:
      body:
        contains:
          - "sync_schedules"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Add sync-schedules command (--database-url-env, --dry-run, --json) with lazy worker.workflows.schedules import (zero factory.yaml flags) and add --sync-schedules / --no-sync-schedules (default True) to dynamic multi-repo serve-worker."
    expect:
      body:
        contains:
          - "CTR-FACTORY-CLI"
          - "0.17.0"
          - "sync_schedules"
          - "--no-sync-schedules"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.17.0 (sequenced after DLT-2026-021's 0.14.0, DLT-2026-014's 0.15.0, and DLT-2026-016's 0.16.0) documenting sync-schedules (PostgreSQL 18 -> Temporal reconciliation; requires optional eidos-factory-worker/temporalio package) and serve-worker --sync-schedules / --no-sync-schedules."
    expect:
      frontmatter:
        version: "0.17.0"
      body:
        contains:
          - "sync-schedules"
          - "--no-sync-schedules"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-API
    details: "Expose CRUD/control endpoints for scheduled_jobs backed by ConsoleScheduleController calling temporalio.client.Client directly via shared factory_core.contracts.workflows helpers (zero worker imports, preserving INV-ARCH-NO-CROSS-SERVICE-IMPORTS), with repo_id disambiguation, PUT update parity with config_routes.py, fail-closed 503 on mutating Temporal RPC errors, schedule_updated SSE events, and audited mutations."
    expect:
      body:
        contains:
          - "/v1/schedules"
          - "ConsoleScheduleController"
  - operation: modify
    target: CMP-CONSOLE-API-APP
    details: "Wire /v1/schedules REST endpoints (matching config_routes.py PUT/POST/DELETE conventions and DLT-2026-016 RBAC roles when applied) and optional schedule_controller parameter on create_console_api_app plus ConsoleScheduleController in apps/console-api/src/console_api/services/clients.py (calling temporalio.client.Client directly with factory_core.contracts.workflows DTOs — zero worker imports); validate 5-field cron, zoneinfo timezone, domain_tag/labels/agent_overrides, and optional manual provider+model pair (400 on partial pair); degrade GET cleanly on Temporal outages while failing closed 503 on mutations (executing Temporal create/update/pause/unpause/delete before persisting DB row); derive last_outcome from latest tickets row; emit schedule_updated SSE and record audit_events."
    expect:
      body:
        contains:
          - "/v1/schedules"
          - "ConsoleScheduleController"
          - "schedule_updated"
  - operation: modify
    target: CTR-FACTORY-CONSOLE-API
    details: "Bump CTR-FACTORY-CONSOLE-API to 0.6.0 (sequenced after DLT-2026-020's 0.3.0, DLT-2026-014's 0.4.0, and DLT-2026-016's 0.5.0) documenting GET/POST /v1/schedules, repo_id-scoped GET/PUT/DELETE /v1/schedules/{schedule_key}, and POST /v1/schedules/{schedule_key}/{pause,resume,trigger} (including direct manual-<uuid> trigger workflow semantics, Auto allocation routing, and Temporal outage 503 vs GET degraded semantics)."
    expect:
      frontmatter:
        version: "0.6.0"
      body:
        contains:
          - "/v1/schedules"
          - "/v1/schedules/{schedule_key}/pause"
          - "/v1/schedules/{schedule_key}/resume"
          - "/v1/schedules/{schedule_key}/trigger"
          - "repo_id"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-WEB
    details: "Add /schedules route (SCR-SCHEDULES) supporting list, pause/resume, run-now, and create/edit/delete sheets (defaulting routing to Auto allocation with optional domain_tag, labels, and per-stage agent_overrides matching SubmitTicketDrawer), plus schedule_updated in SSE_MUTATION_EVENTS."
    expect:
      body:
        contains:
          - "SCR-SCHEDULES"
          - "/schedules"
          - "schedule_updated"
  - operation: modify
    target: CLT-FACTORY-CONSOLE
    details: "Bump CLT-FACTORY-CONSOLE to 0.5.0 (sequenced after DLT-2026-022's 0.2.0, DLT-2026-014's 0.3.0, and DLT-2026-016's 0.4.0) registering SCR-SCHEDULES in screens."
    expect:
      frontmatter:
        version: "0.5.0"
        screens:
          - "SCR-SCHEDULES"
  - operation: add
    target: SCR-SCHEDULES
    details: "Add Operator Console screen spec at eidos/design/clients/factory-console/screens/schedules.md (route /schedules, version 0.1.0) showing cron/timezone, routing mode (Auto vs manual provider+model), next/last run status, pause/resume, trigger-now, recreated-key skip_if_open note, and create/edit/delete sheet."
    expect:
      frontmatter:
        version: "0.1.0"
        route: "/schedules"
      body:
        contains:
          - "Auto"
          - "Pause"
          - "Run Now"
  - operation: modify
    target: CAP-OPERATOR-CONSOLE
    details: "Bump CAP-OPERATOR-CONSOLE to 0.6.0 (sequenced after DLT-2026-022's 0.3.0, DLT-2026-014's 0.4.0, and DLT-2026-016's 0.5.0) adding SCR-SCHEDULES, extending INV-CONSOLE-MUTATION-AUDIT-LOG to /v1/schedules mutations, and registering INV-SCHEDULE-API-GUARDS-AND-AUDIT."
    expect:
      frontmatter:
        version: "0.6.0"
        experience.screens:
          - "SCR-SCHEDULES"
        technical.invariants.id:
          - "INV-CONSOLE-MUTATION-AUDIT-LOG"
          - "INV-SCHEDULE-API-GUARDS-AND-AUDIT"
  - operation: modify
    target: INV-CONSOLE-MUTATION-AUDIT-LOG
    details: "Extend INV-CONSOLE-MUTATION-AUDIT-LOG rule to include /v1/schedules create, update, delete, pause, resume, and trigger mutations."
    expect:
      frontmatter:
        rule: "schedules"
        test_binding: "apps/console-api/tests/test_console_api.py::test_console_mutations_record_audit_events_and_enforce_guards"
  - operation: modify
    target: CAP-ORCHESTRATION-AND-BROKERING
    details: "Bump CAP-ORCHESTRATION-AND-BROKERING to 0.2.0 registering CMP-WORKFLOW-SCHEDULES, INV-SCHEDULE-VALIDATION-AND-ROUTING, INV-SCHEDULE-DB-CONSTRAINTS-AND-SYNC, INV-SCHEDULE-TRIGGER-IDEMPOTENT-AND-GATED, and INV-SCHEDULE-WORKER-AUTOSYNC."
    expect:
      frontmatter:
        version: "0.2.0"
        technical.components:
          - "CMP-WORKFLOW-SCHEDULES"
        technical.invariants.id:
          - "INV-SCHEDULE-VALIDATION-AND-ROUTING"
          - "INV-SCHEDULE-DB-CONSTRAINTS-AND-SYNC"
          - "INV-SCHEDULE-TRIGGER-IDEMPOTENT-AND-GATED"
          - "INV-SCHEDULE-WORKER-AUTOSYNC"
  - operation: add
    target: INV-SCHEDULE-VALIDATION-AND-ROUTING
    details: "Bind schedule validation (5-field cron, zoneinfo timezone, lowercase schedule_key, jitter/overlap limits, non-empty prompt_text, optional manual provider+model pair rejecting partial pairs) and Auto allocation_rules resolution at trigger time."
    expect:
      frontmatter:
        rule: "zoneinfo"
        test_binding: "packages/factory-core/tests/test_schedules.py::test_schedule_validation_and_auto_routing"
  - operation: add
    target: INV-SCHEDULE-DB-CONSTRAINTS-AND-SYNC
    details: "Bind migration 0007 CHECK constraints (cron/jitter/overlap/mode/kind/schedule_key, non-empty prompt_text) and InMemory/Postgres UNIQUE (repo_id, external_forge, external_issue_id) parity distinguishing tickets_repo_id_external_forge_external_issue_id_key from other 23505 constraints."
    expect:
      frontmatter:
        rule: "0007"
        test_binding: "packages/factory-core/tests/test_schedules.py::test_schedule_store_constraints_and_dedupe"
  - operation: add
    target: INV-SCHEDULE-TRIGGER-IDEMPOTENT-AND-GATED
    details: "Bind ScheduledTicketTriggerWorkflow determinism (TemporalScheduledStartTime from search_attributes, decoupled start_workflow id='ticket-{repo_id}-{ticket_id}' with WorkflowIDReusePolicy.REJECT_DUPLICATE, self-healing on DuplicateExternalTicketError + WorkflowAlreadyStartedError), circuit-breaker gating, skip_if_open active-ticket guard, and SinglePRTicketWorkflow governance."
    expect:
      frontmatter:
        rule: "ticket-{repo_id}-{ticket_id}"
        test_binding: "apps/worker/tests/test_scheduled_trigger_workflow.py::test_scheduled_trigger_dedupes_gates_breaker_and_skips_open"
  - operation: add
    target: INV-SCHEDULE-API-GUARDS-AND-AUDIT
    details: "Bind Console API schedule repo_id disambiguation, validation (400 on partial provider/model pair, invalid cron/tz, or empty prompt_text), fail-closed 503 on mutating Temporal errors with Temporal-before-DB ordering across POST/PUT/DELETE/pause/resume, schedule_updated SSE emission, and append-only audit_events recording."
    expect:
      frontmatter:
        rule: "503"
        test_binding: "apps/console-api/tests/test_console_api.py::test_console_schedule_crud_guards_and_audit"
  - operation: add
    target: INV-SCHEDULE-WORKER-AUTOSYNC
    details: "Bind serve-worker default DB-to-Temporal schedule reconciliation (honoring --no-sync-schedules and --dry-run) and Temporal sandbox-safe ScheduledTicketTriggerWorkflow registration."
    expect:
      frontmatter:
        rule: "sync"
        test_binding: "apps/worker/tests/test_worker.py::test_worker_schedule_autosync_and_sandbox_registration"
---
# SpecDelta: Add Recurring Scheduled Agent Jobs via Temporal Schedules, PostgreSQL 18, and Operator Console

## Problem Statement
`eidos-factory` currently executes tickets and workflows only when triggered manually (via `POST /v1/tickets`, webhooks, or Console buttons). `DeltaArchiveWorkflow` and `WaveMergeWorkflow` are registered on Temporal workers, but zero Temporal `Schedule` resources and zero recurring agent ticket flows exist. Following `DLT-2026-020` (PostgreSQL 18 single source of truth; `factory.yaml` retired) and `DLT-2026-021`/`DLT-2026-022` (ACP dual harnesses, versioned agents, priority `allocation_rules`, Auto dispatch), teams need a durable way to schedule recurring agent jobs (e.g., weekly spec/memory hygiene audits, dependency upgrades, flaky-test triage) directly in PostgreSQL 18 via the Operator Console (`/schedules`) and Temporal native Schedules without introducing a separate cron daemon or bypassing `delta_locks`, Option 1 approval, the circuit breaker, or `audit_events`.

## Decisions Summary (Recorded on `CNT-FACTORY-DB` & `CNT-FACTORY-WORKFLOWS` upon Apply)
To avoid `DUPLICATE_DECISION` during `eidos delta verify`, the three formal `decisions:` entries (with `rejected_alternatives`) live exclusively on their owning containers upon implementation:
- **`DEC-DB-SCHEDULED-JOBS-PG-SOURCE`** (`CNT-FACTORY-DB`): Store recurring jobs strictly in PostgreSQL 18 (`scheduled_jobs`, migration `0007` chained after `0006_remote_index_config`) with an extensible `kind` column (`'ticket'` in Phase 1; future maintenance kinds `'delta_archive'`, `'wave_merge'`, `'index_snapshot'` require zero table rewrite). Drop retired `factory.yaml` `source='config'` / `prompt_file` dependencies: all prompts are stored inline in `prompt_text`, and `provider`/`model` are optional so schedules default to dynamic **Auto** routing via `allocation_rules` (with optional `domain_tag`, `labels`, and `agent_overrides`).
- **`DEC-WORKFLOWS-TEMPORAL-SCHEDULES-VIA-TICKETS`** (`CNT-FACTORY-WORKFLOWS`): Execute schedules via **Temporal native `Schedule`s** (zero extra scheduler daemon, zero K8s `CronJob`s). Each schedule fires a tiny `ScheduledTicketTriggerWorkflow` that reads `TemporalScheduledStartTime` from system **Search Attributes**, checks the PostgreSQL circuit breaker and `skip_if_open` guard, inserts a real `tickets` row (`external_forge='schedule'`, `external_issue_id='<schedule_key>|<window_key>'` reusing `UNIQUE (repo_id, external_forge, external_issue_id)` with zero `tickets` migration), and dispatches a decoupled `SinglePRTicketWorkflow` using the exact existing ID contract `f"ticket-{repo_id}-{ticket_id}"`.
- **`DEC-WORKFLOWS-AUTOSYNC-ON-WORKER-START`** (`CNT-FACTORY-WORKFLOWS`): Provide both an explicit `eidos-factory sync-schedules` command (reconciling PostgreSQL 18 `scheduled_jobs` → Temporal `Schedule`s for CI/recovery) **and** automatic idempotent reconciliation on `serve-worker` startup by default (`--no-sync-schedules` opt-out; `--dry-run` prints planned schedules without connecting). Disabled rows in PostgreSQL keep their Temporal schedule **paused** so execution history remains intact.

## Proposed Specification Changes
1. **Database Schema (Migration `0007`, `CNT-FACTORY-DB`, `CMP-DB-MODELS`, `CMP-DB-REPOSITORY`)**:
   - `packages/factory-core/src/factory_core/db/migrations/007_scheduled_jobs.sql` + Alembic revision `0007_scheduled_jobs.py` (linear head after `0006_remote_index_config.py`; update `DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE` text to cover `001` through `007`):
     - `scheduled_jobs`: `id` (`BIGSERIAL PK`), `repo_id` (`BIGINT FK repos(id)`), `schedule_key` (`TEXT NOT NULL CHECK (schedule_key ~ '^[a-z0-9][a-z0-9-]{0,62}$')`), `kind` (`TEXT CHECK (kind IN ('ticket'))`), `enabled` (`BOOLEAN NOT NULL DEFAULT true`), `cron` (`TEXT NOT NULL CHECK (array_length(regexp_split_to_array(btrim(cron), '\s+'), 1) = 5)`), `timezone` (`TEXT NOT NULL DEFAULT 'UTC'`), `jitter_seconds` (`INTEGER NOT NULL DEFAULT 0 CHECK (jitter_seconds BETWEEN 0 AND 86400)`), `overlap_policy` (`TEXT NOT NULL DEFAULT 'skip' CHECK (overlap_policy IN ('skip', 'buffer_one'))`), `skip_if_open` (`BOOLEAN NOT NULL DEFAULT true`), `mode` (`TEXT NOT NULL CHECK (mode IN ('direct', 'planned', 'exploration'))`), `title` (`TEXT NOT NULL`), `prompt_text` (`TEXT NOT NULL CHECK (btrim(prompt_text) <> '')`), `provider` (`TEXT`), `model` (`TEXT`), `domain_tag` (`TEXT`), `labels` (`JSONB NOT NULL DEFAULT '[]'::jsonb`), `agent_overrides` (`JSONB NOT NULL DEFAULT '{}'::jsonb`), `priority` (`INTEGER NOT NULL DEFAULT 150`), `temporal_schedule_id` (`TEXT NOT NULL UNIQUE`, pinned format `f"factory-schedule-{repo_id}-{schedule_key}"`), `created_by` (`TEXT NOT NULL`), `updated_by` (`TEXT NOT NULL`), `created_at` (`TIMESTAMPTZ`), `updated_at` (`TIMESTAMPTZ`), `UNIQUE (repo_id, schedule_key)`, `CHECK ((provider IS NULL) = (model IS NULL))`.
   - `ScheduledJob` SQLModel table model + `ScheduledJobRecord` + `DuplicateExternalTicketError`:
     - Enforce `UNIQUE (repo_id, external_forge, external_issue_id)` (NULL-distinct) in **both** `InMemoryFactoryStateStore.create_ticket()` and `PostgresFactoryStateStore.create_ticket()` (distinguishing constraint `tickets_repo_id_external_forge_external_issue_id_key` from `pkey` and `uq_tickets_awaiting_approval_pr` instead of collapsing all SQLSTATE `23505` errors).
     - Add `list_scheduled_jobs`, `get_scheduled_job`, `get_ticket_by_external_issue`, `create_scheduled_job`, `update_scheduled_job`, `set_scheduled_job_enabled`, `delete_scheduled_job`, `has_open_scheduled_ticket`, and `get_latest_scheduled_ticket` (checking `external_forge = 'schedule'` and escaped `LIKE '<schedule_key>|%' ESCAPE '\'`, using existing `_escape_ilike`).
2. **Shared Contracts & Temporal Schedule Trigger Workflow (`CNT-FACTORY-CONTRACTS`, `CMP-CORE-CONTRACTS`, `CNT-FACTORY-WORKFLOWS`, `CMP-WORKFLOW-SCHEDULES`, `CMP-WORKFLOW-WORKER`)**:
   - `packages/factory-core/src/factory_core/contracts/workflows.py` (`temporalio`-free): add `SCHEDULED_TRIGGER_WORKFLOW_NAME`, `ScheduledTriggerInput`, and `temporal_schedule_id(repo_id, schedule_key)` helper shared cleanly between `worker` and `console-api` with zero cross-service imports (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`).
   - `apps/worker/src/worker/workflows/scheduled_trigger.py` (sandbox-safe; eagerly re-exported via `apps/worker/src/worker/__init__.py` alongside `SinglePRTicketWorkflow`, `DeltaArchiveWorkflow`, and `WaveMergeWorkflow`): `ScheduledTicketTriggerWorkflow` executing `check_and_create_scheduled_ticket` activity. Reads `TemporalScheduledStartTime` from `workflow.info().search_attributes` / `typed_search_attributes`, falling back to `workflow.info().start_time`, and accepts `manual_window_key` (e.g., `manual-<uuid>`) for manual `Run Now` triggers.
   - `apps/worker/src/worker/workflows/schedules.py` (added to `_LAZY_EXPORTS` in `apps/worker/src/worker/__init__.py` PEP 562 `__getattr__`): `ScheduleManager` (mapping `ScheduledJobRecord` to `temporalio.client.Schedule` using `temporal_schedule_id(repo_id, schedule_key)`, `ScheduleSpec(cron_expressions=[...], time_zone_name=..., jitter=...)`, `SchedulePolicy(overlap=...)`, `ScheduleActionStartWorkflow`) and `reconcile_temporal_schedules` (idempotent PostgreSQL 18 → Temporal sync, pausing schedules whose DB row has `enabled=false`).
   - **Auto routing & crash-safe dispatch in `check_and_create_scheduled_ticket`**:
     - Checks `is_dispatch_allowed` (skipping cleanly when circuit breaker is open) and `skip_if_open`.
     - Persists only `external_forge='schedule'` and `external_issue_id=f"{schedule_key}|{window_key}"` on `tickets` (**zero `tickets` migration** — live `tickets` has no `domain_tag`/`labels`/`agent_overrides`/`provider`/`model` columns).
     - Resolves Auto `provider`/`model` via `match_allocation_rule` for the primary stage (`research` for `exploration`, `build` for `planned`/`direct`) when `scheduled_jobs.provider`/`model` are omitted (so `SinglePRTicketWorkflow` fallback stages always have a non-empty `provider`/`model` queue), constructs `TicketWorkflowInput` carrying `domain_tag`, `labels`, `agent_overrides`, and resolved `provider`/`model` directly from the `scheduled_jobs` row, and records the resolved routing snapshot in `audit_events.payload`.
     - Dispatches decoupled `client.start_workflow(SinglePRTicketWorkflow.run, ..., id=f"ticket-{repo_id}-{ticket_id}", task_queue=base_queue, id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)`.
     - **Self-healing atomicity**: if `create_ticket` raises `DuplicateExternalTicketError`, fetches the existing ticket via `get_ticket_by_external_issue`, rebuilds `TicketWorkflowInput` from the `scheduled_jobs` row, and calls `start_workflow` idempotently with `REJECT_DUPLICATE` (treating `WorkflowAlreadyStartedError` as already dispatched).
   - `build_workers` registers `ScheduledTicketTriggerWorkflow` and `check_and_create_scheduled_ticket` on `base_queue`. `serve-worker` runs DB-to-Temporal reconciliation before calling `run_workers` (or passes an explicit `sync_schedules: bool = True` kwarg into `run_workers` reading `activities._state_store`).
3. **CLI (`CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI` `0.17.0`)**:
   - `eidos-factory sync-schedules [--database-url-env ENV] [--dry-run] [--json]` — reads `scheduled_jobs` from PostgreSQL 18 and reconciles Temporal Schedules (zero `factory.yaml` flags). Lazily imports `worker.workflows.schedules` (explicitly allowed in `cli.py` under `INV-ARCH-NO-CROSS-SERVICE-IMPORTS`) with friendly `ModuleNotFoundError` diagnostics matching `serve-worker`.
   - `eidos-factory serve-worker` gains `--sync-schedules / --no-sync-schedules` (default `True`), reflecting planned schedule sync in `--dry-run` JSON.
4. **Console API (`CNT-FACTORY-CONSOLE-API`, `CMP-CONSOLE-API-APP`, `CTR-FACTORY-CONSOLE-API` `0.6.0`)**:
   - Define `ConsoleScheduleController` in `apps/console-api/src/console_api/services/clients.py` and accept an optional `schedule_controller` parameter on `create_console_api_app` (keeping existing callers unchanged).
   - Consistent `repo_id` disambiguation across `{schedule_key}` routes; uses `PUT` matching `config_routes.py` conventions.
   - `GET /v1/schedules` (`?repo_id=&enabled=`) — returns DB rows enriched with live Temporal schedule state (`paused`, `next_run_at`, `last_started_at`, `last_workflow_id` from `ScheduleInfo.recent_actions[-1].action`) and `last_outcome` from `get_latest_scheduled_ticket` (degrades cleanly to `temporal_status: "unavailable"` when Temporal is down).
   - `GET /v1/schedules/{schedule_key}?repo_id=<id>` — single schedule + recent triggered tickets.
   - `POST /v1/schedules` — creates schedule (validates 5-field cron, `zoneinfo` timezone, non-empty `prompt_text`, optional manual `provider`+`model` pair rejecting partial pairs with `400`, executes Temporal `create_schedule` **before** persisting DB row, failing closed `503` on Temporal errors and cleaning up on DB conflict; emits `schedule_updated` SSE; audited).
   - `PUT /v1/schedules/{schedule_key}` — updates schedule (same validation; Temporal-before-DB ordering, failing closed `503`; emits `schedule_updated` SSE; audited).
   - `DELETE /v1/schedules/{schedule_key}` — deletes Temporal handle ignoring `NotFound` **before** deleting DB row (failing closed `503` on Temporal errors; preserves historical `tickets` rows; emits `schedule_updated` SSE; audited).
   - `POST /v1/schedules/{schedule_key}/pause` and `/resume` — executes Temporal pause/unpause **before** updating DB `enabled` (failing closed `503`; emits `schedule_updated` SSE; audited).
   - `POST /v1/schedules/{schedule_key}/trigger` — checks circuit breaker (`503` if open) and starts `ScheduledTicketTriggerWorkflow` directly with `manual_window_key = f"manual-{uuid4().hex}"` (returns `202`; fails closed `503`; audited).
   - **RBAC note (`DLT-2026-016`)**: `viewer` reads `/v1/schedules*`, `operator` pauses/resumes/triggers, `admin` creates/updates/deletes and runs `sync-schedules`.
5. **Console Web (`CNT-FACTORY-CONSOLE-WEB`, `CLT-FACTORY-CONSOLE` `0.5.0`, `SCR-SCHEDULES`)**:
   - Add `eidos/design/clients/factory-console/screens/schedules.md` (`route: "/schedules"`, noting recreated-key `skip_if_open` behavior), `apps/console/app/routes/schedules.tsx` (using shadcn/ui primitives, Auto routing default + optional `domain_tag`/`labels`/per-stage `agent_overrides` matching `SubmitTicketDrawer.tsx`, `ConfirmActionButton` for delete), nav link + `schedule_updated` in `SSE_MUTATION_EVENTS` in `console-layout.tsx`, route entry in `apps/console/app/routes.ts`, client methods in `apps/console/app/lib/api.server.ts`, and types in `apps/console/app/lib/types.ts`.

## Security & Trust Boundary
- **No Unbounded File Inclusion**: Eliminating `prompt_file` keeps all scheduled prompts inline in PostgreSQL 18 (`prompt_text`), removing symlink/path-traversal surface entirely.
- **No Bypass of Governance**: Every scheduled agent run becomes a normal `tickets` row running `SinglePRTicketWorkflow` under `id=f"ticket-{repo_id}-{ticket_id}"` (same `delta_locks`, Option 1 approval, atomic `runtime_leases`, ACP deny-by-default permissions, and circuit breaker).
- **Zero Extra Dependencies / Zero LLM SDKs (`POL-ZERO-LLM-SDKS`)**: Uses existing `temporalio.client` Schedule APIs and stdlib `zoneinfo` — zero new PyPI packages.

## Sequencing & Dependencies
- **`DLT-2026-013`, `DLT-2026-015`, `DLT-2026-018`, `DLT-2026-019`, `DLT-2026-020`, `DLT-2026-021`, `DLT-2026-022`**: Already applied on `main` (`67c4ddc`).
- **Apply `DLT-2026-017` after `DLT-2026-014` and `DLT-2026-016`**: chains migration `0007` after `0006`, `CTR-FACTORY-CLI` `0.17.0`, `CTR-FACTORY-CONSOLE-API` `0.6.0`, `CLT-FACTORY-CONSOLE` `0.5.0`, `CAP-OPERATOR-CONSOLE` `0.6.0`, and `CAP-ORCHESTRATION-AND-BROKERING` `0.2.0`.

## Non-Goals
- No `factory.yaml` `x-eidos.schedules[]` loader or `prompt_file` support (PostgreSQL 18 is single source of truth per `DLT-2026-020`).
- No maintenance schedule kinds (`delta_archive`, `wave_merge`, `index_snapshot`) in Phase 1 (schema `kind` column keeps them additive later).
- No auto-merge override for scheduled agent tickets.
- No separate cron daemon or Kubernetes `CronJob` manifests (uses Temporal native Schedules).
- No new external dependencies (`croniter`, Celery Beat, APScheduler, etc.) or LLM SDKs (`POL-ZERO-LLM-SDKS`).

## Implementation Plan
1. **Migration & Store (`CNT-FACTORY-DB`, `CMP-DB-MODELS`, `CMP-DB-REPOSITORY`)**: Author `packages/factory-core/src/factory_core/db/migrations/007_scheduled_jobs.sql`, `alembic/versions/0007_scheduled_jobs.py` (covered via parent `CNT-FACTORY-DB`), `ScheduledJob` in `models.py`, and `ScheduledJobRecord` + `DuplicateExternalTicketError` + `UNIQUE (repo_id, external_forge, external_issue_id)` enforcement in both `memory_store.py` and `postgres_store.py`, plus store methods across `{types,memory_store,postgres_store,repository}.py`.
2. **Shared Contracts, Temporal Workflows & Worker (`CNT-FACTORY-CONTRACTS`, `CMP-CORE-CONTRACTS`, `CNT-FACTORY-WORKFLOWS`, `CMP-WORKFLOW-SCHEDULES`, `CMP-WORKFLOW-WORKER`)**: Add `temporalio`-free `SCHEDULED_TRIGGER_WORKFLOW_NAME`, `ScheduledTriggerInput`, and `temporal_schedule_id` to `packages/factory-core/src/factory_core/contracts/workflows.py`. Implement `apps/worker/src/worker/workflows/scheduled_trigger.py` (sandbox-safe, eagerly exported in `apps/worker/src/worker/__init__.py`) and `schedules.py` (`ScheduleManager` + `reconcile_temporal_schedules`, added to `_LAZY_EXPORTS`), register in `apps/worker/src/worker/activities/worker.py`, build `TicketWorkflowInput` from `scheduled_jobs` (zero `tickets` migration), and run reconciliation in `serve-worker` before `run_workers` when `sync_schedules=True`.
3. **CLI (`CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI`)**: Add `sync_schedules` / `sync-schedules` (lazy-importing `worker.workflows.schedules` with friendly `ModuleNotFoundError` diagnostics) and `serve-worker --sync-schedules / --no-sync-schedules` in `packages/factory-core/src/factory_core/cli.py`.
4. **Console API (`CNT-FACTORY-CONSOLE-API`, `CMP-CONSOLE-API-APP`, `CTR-FACTORY-CONSOLE-API`)**: Wire `ConsoleScheduleController` (calling `temporalio.client.Client` directly with `factory_core.contracts.workflows` DTOs — zero `worker` imports; optional `schedule_controller` arg on `create_console_api_app`) and `repo_id`-scoped `/v1/schedules*` routes (`GET/POST/PUT/DELETE/pause/resume/trigger`) in `apps/console-api/src/console_api/{services/clients,api/serializers,api/app,api/openapi.yaml}` (`0.6.0`; apply `DLT-2026-016` RBAC guards when present), emitting `schedule_updated` SSE events and `audit_events`.
5. **Console Web (`CNT-FACTORY-CONSOLE-WEB`, `CLT-FACTORY-CONSOLE`, `SCR-SCHEDULES`)**: Author `eidos/design/clients/factory-console/screens/schedules.md`, implement `apps/console/app/routes/schedules.tsx`, and wire `routes.ts`, `console-layout.tsx` (nav link + `schedule_updated` SSE event), `api.server.ts`, and `types.ts`.
6. **Capabilities, Tests & Gates (`CAP-OPERATOR-CONSOLE`, `CAP-ORCHESTRATION-AND-BROKERING`, `INV-*`)**:
   - Update `operator-console.md` (`0.6.0`), `orchestration-and-brokering.md` (`0.2.0`), `eidos/architecture/containers/factory-db.md` (`DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE` `001`..`007`), and extend `INV-CONSOLE-MUTATION-AUDIT-LOG`.
   - Update `packages/factory-core/tests/test_migrations.py` (`["0007", "0006", "0005", "0004", "0003", "0002", "0001"]`, `expected_tables`, `expected_constraints`, `run_downgrade("0007:base", sql=True)`, SQLModel parity).
   - Add `packages/factory-core/tests/test_schedules.py::test_schedule_validation_and_auto_routing` (`INV-SCHEDULE-VALIDATION-AND-ROUTING`) and `test_schedule_store_constraints_and_dedupe` (`INV-SCHEDULE-DB-CONSTRAINTS-AND-SYNC`).
   - Add `apps/worker/tests/test_scheduled_trigger_workflow.py::test_scheduled_trigger_dedupes_gates_breaker_and_skips_open` (`INV-SCHEDULE-TRIGGER-IDEMPOTENT-AND-GATED`).
   - Add `apps/console-api/tests/test_console_api.py::test_console_schedule_crud_guards_and_audit` (`INV-SCHEDULE-API-GUARDS-AND-AUDIT`) and update `test_console_mutations_record_audit_events_and_enforce_guards` + `test_console_api_auth_fail_closed`.
   - Add `apps/worker/tests/test_worker.py::test_worker_schedule_autosync_and_sandbox_registration` (`INV-SCHEDULE-WORKER-AUTOSYNC`), plus Console client/route checks in `apps/console/tests/{api.server.test.ts,routes.test.tsx}`.
   - Run `eidos delta verify DLT-2026-017`, fresh adversarial diff review, `eidos delta apply DLT-2026-017`, and final `eidos drift --uncommitted --json`.
