---
type: delta/mutation
id: DLT-2026-008-WIRE-END-67CD
title: "Wire End-to-End Persistence, Temporal Sandbox, Stage Context, and Forge Reliability"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate Temporal workflow sandbox import crashes, disconnected DB lifecycle/lock cleanup, missing Stage 2/3 workspace context, multi-pod artifact staging gaps, GitLab commit/MR bugs, missing HTTP connection pooling/retries, and Index Service secret leakage/concurrency blocking."
mutations:
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Add migration 0003 (tickets.draft_head_sha, staged_artifacts table, and six FK/concurrency indexes), offline env.py DATABASE_URL isolation, and per-repo advisory lock on release."
    expect:
      body:
        contains:
          - "003_staged_artifacts_and_indexes.sql"
          - "staged_artifacts"
          - "draft_head_sha"
  - operation: modify
    target: CMP-DB-MODELS
    details: "Add StagedArtifact SQLModel table, Ticket.draft_head_sha, and migration 0003 concurrency indexes."
    expect:
      body:
        contains:
          - "StagedArtifact"
          - "draft_head_sha"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Add RepoRecord, WorkerRunRecord, WaveBatchRecord, repo/ticket/run/wave/artifact methods, draft_head_sha matching, write-lock downgrade guard, and advisory-locked release_locks."
    expect:
      body:
        contains:
          - "RepoRecord"
          - "WorkerRunRecord"
          - "WaveBatchRecord"
  - operation: modify
    target: CMP-SCHEDULER-LOCK-MANAGER
    details: "Reject control chars, empty // segments, ., and .. in canonical file_path lock normalization."
    expect:
      body:
        contains:
          - "control characters"
  - operation: modify
    target: CMP-FORGE-BROKER-PROTOCOL
    details: "Add PRClosedEvent, DraftSpecPRRequest.draft flag, HTTP retry/backoff helpers, and verify_and_parse_pr_closed protocol method."
    expect:
      body:
        contains:
          - "PRClosedEvent"
          - "request_with_retry"
  - operation: modify
    target: CNT-FACTORY-FORGE-BROKER
    details: "Sync Public Surface with PRClosedEvent and HTTP retry/backoff helpers."
    expect:
      body:
        contains:
          - "PRClosedEvent"
          - "request_with_retry"
  - operation: modify
    target: CMP-FORGE-BROKER-GITHUB
    details: "Add pooled loop-aware httpx.AsyncClient with aclose(), bounded retry/backoff, idempotent open_draft_pr, and verify_and_parse_pr_closed."
    expect:
      body:
        contains:
          - "verify_and_parse_pr_closed"
          - "aclose()"
  - operation: modify
    target: CMP-FORGE-BROKER-GITLAB
    details: "Add pooled client, retries, per-file X-Gitlab-Last-Commit-Id via HEAD, chmod action, repeating Draft prefix stripping, idempotent MR/status, fast-forward merge fallback, and verify_and_parse_pr_closed."
    expect:
      body:
        contains:
          - "X-Gitlab-Last-Commit-Id"
          - "verify_and_parse_pr_closed"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Add DEC-WORKFLOWS-POSTGRES-STAGED-ARTIFACTS, PEP 562 lazy __getattr__ for Temporal SandboxedWorkflowRunner, and sync Public Surface."
    expect:
      body:
        contains:
          - "PostgresPatchArtifactStore"
          - "SandboxedWorkflowRunner"
          - "PatchArtifactStoreProtocol"
  - operation: modify
    target: CMP-WORKFLOW-SINGLE-PR
    details: "Route review_changes to reviewer_provider queue, propagate delta_path/title/body/file_paths, cap rejected approvals, add heartbeats, and separate publish_commit_statuses after publish_and_mark_ready."
    expect:
      body:
        contains:
          - "reviewer_provider"
          - "publish_commit_statuses"
  - operation: modify
    target: CMP-WORKFLOW-WORKER
    details: "Add background activity heartbeating, all 18 Eidos entity prefixes + blast: scope mapping, publish_commit_statuses activity, and SIGTERM/SIGINT graceful shutdown."
    expect:
      body:
        contains:
          - "publish_commit_statuses"
          - "SIGTERM"
  - operation: modify
    target: CMP-WORKFLOW-STAGE-EXECUTOR
    details: "Add PatchArtifactStoreProtocol, PostgresPatchArtifactStore, seeded Stage 2 and patched Stage 3 workspaces, DB lifecycle updates, blast-radius locks, JSONL/fenced verdict parsing, and isolated archive PR."
    expect:
      body:
        contains:
          - "PostgresPatchArtifactStore"
          - "verify_and_fetch_pinned_spec_approval"
          - "IndexBlastRadiusProtocol"
  - operation: modify
    target: CMP-INTAKE-HTTP-APP
    details: "Persist tickets via upsert_ticket with cross-repo collision guard, enforce REJECT_DUPLICATE, wire reviewer_provider, handle NOT_FOUND/FAILED_PRECONDITION signals, and release delta_locks on PR-closed/merged webhooks."
    expect:
      body:
        contains:
          - "upsert_ticket"
          - "REJECT_DUPLICATE"
  - operation: modify
    target: CNT-FACTORY-INTAKE
    details: "Document PostgreSQL ticket persistence, REJECT_DUPLICATE, and PR-closed/merged webhook lock release."
    expect:
      body:
        contains:
          - "upsert_ticket"
          - "delta_locks"
  - operation: modify
    target: CTR-FACTORY-INTAKE-API
    details: "Bump contract to 0.3.0 documenting ticket persistence, cross-repo 409 guard, and PR-closed/merged webhook lock release."
    expect:
      frontmatter:
        version: "0.3.0"
      body:
        contains:
          - "delta_locks"
  - operation: modify
    target: CMP-INDEX-SERVICE-CLIENT
    details: "Strip ambient secrets from subprocess env, reject glob chars, and run native asyncio.create_subprocess_exec bounded by asyncio.Semaphore with timeout/cancel kill."
    expect:
      body:
        contains:
          - "asyncio.create_subprocess_exec"
          - "Semaphore"
  - operation: modify
    target: CNT-FACTORY-INDEX-SERVICE
    details: "Document secret-stripped async subprocess execution and Semaphore concurrency cap."
    expect:
      body:
        contains:
          - "Semaphore"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CLI contract to 0.7.0 adding register-repo, serve-intake --reviewer-provider, serve-worker --artifact-backend, and db-upgrade password redaction."
    expect:
      frontmatter:
        version: "0.7.0"
      body:
        contains:
          - "eidos-factory register-repo"
          - "--artifact-backend"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Add register_repo to CNT-FACTORY-CLI Public Surface."
    expect:
      body:
        contains:
          - "register_repo"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Add register_repo to CMP-FACTORY-CLI-APP Public Surface."
    expect:
      body:
        contains:
          - "register_repo"
vcs:
  branch: main
  base_commit: c4e2031de906a9b4f4a774f15e72d1f813345cd0
---
# SpecDelta: Wire End-to-End Persistence, Temporal Sandbox, Stage Context, and Forge Reliability

## Problem Statement
Close Batch 2 critical, high, and medium end-to-end reliability findings from the deep review:
- Temporal `SandboxedWorkflowRunner` failed importing `workflows/__init__.py` because `executor.py` / `worker.py` were imported eagerly.
- PostgreSQL operational tables (`repos`, `tickets`, `worker_runs`, `wave_batches`, `audit_events`) were never populated during ticket intake or worker execution, and `delta_locks` leaked forever on PR merge/close.
- Stage 2 Builder and Stage 3 Reviewer lacked real repository seeding (Builder didn't see the approved SpecDelta file on disk; Reviewer ran on an unpatched repository checkout).
- Multi-pod workers needed shared patch/review artifact staging (`PostgresPatchArtifactStore` backed by `staged_artifacts` migration `0003`) rather than pod-local files only.
- GitLab commits lacked per-file `X-Gitlab-Last-Commit-Id` resolution and `chmod` actions, MR un-drafting missed `[Draft]`/`(Draft)` prefixes, brokers lacked pooled clients and rate-limit/5xx retries, and `ReadOnlyIndexService` leaked `FACTORY_API_TOKEN` to child subprocesses and used blocking thread subprocesses.

## Proposed Specification Changes
- **Persistence & Locks (`CNT-FACTORY-DB`, `CMP-DB-MODELS`, `CMP-DB-REPOSITORY`, `CMP-SCHEDULER-LOCK-MANAGER`)**: Add Alembic revision `0003` (`staged_artifacts` table, `tickets.draft_head_sha`, six concurrency indexes), isolate offline `env.py` from ambient `DATABASE_URL`, add full repo/ticket/run/wave/artifact repository methods, advisory-lock `release_locks`, guard write-lock downgrades, and enforce canonical file-path lock validation.
- **Forge Brokers (`CNT-FACTORY-FORGE-BROKER`, `CMP-FORGE-BROKER-PROTOCOL`, `CMP-FORGE-BROKER-GITHUB`, `CMP-FORGE-BROKER-GITLAB`)**: Add pooled loop-aware `httpx.AsyncClient` with `aclose()`, bounded retries with `Retry-After`, idempotent Draft/ready PR/MR creation and GitLab commit status, GitLab per-file `last_commit_id` & `chmod` actions, repeating Draft prefix stripping, fast-forward merge fallback, and `PRClosedEvent` / `verify_and_parse_pr_closed`.
- **Workflows & Stage Executor (`CNT-FACTORY-WORKFLOWS`, `CMP-WORKFLOW-SINGLE-PR`, `CMP-WORKFLOW-WORKER`, `CMP-WORKFLOW-STAGE-EXECUTOR`)**: PEP 562 lazy `__getattr__` for Temporal sandbox compatibility, `PatchArtifactStoreProtocol` + `PostgresPatchArtifactStore` + `FilesystemPatchArtifactStore` (`0o700`/`0o600` & TTL prune), seeded Stage 2 & patched Stage 3 workspaces, DB lifecycle/run/audit writes, 1-hop `IndexBlastRadiusProtocol` locks, JSONL/single-fence verdict parsing, activity heartbeats, separate `publish_commit_statuses`, full 18 Eidos entity prefixes + `blast:` locks, graceful `SIGTERM`/`SIGINT` worker drain, and isolated archive PR creation.
- **Intake, Index Service & CLI (`CNT-FACTORY-INTAKE`, `CMP-INTAKE-HTTP-APP`, `CTR-FACTORY-INTAKE-API`, `CNT-FACTORY-INDEX-SERVICE`, `CMP-INDEX-SERVICE-CLIENT`, `CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI`)**: Wire `register-repo`, `upsert_ticket` with cross-repo collision guard, `REJECT_DUPLICATE`, `reviewer_provider`, PR-closed/merged webhook lock release, secret-stripped `Semaphore`-bounded async index subprocesses, `--artifact-backend postgres|filesystem`, and comprehensive `db-upgrade` password redaction.

## Implementation Plan
1. Apply DB migration `0003`, SQLModel `StagedArtifact`, `FactoryStateStore` methods, and canonical lock path validation (`src/eidos_factory/db/`, `src/eidos_factory/scheduler/locks.py`).
2. Harden GitHub and GitLab brokers with pooled clients, retry/backoff, idempotency, GitLab per-file `last_commit_id`/`chmod`, and PR-closed webhook parsing (`src/eidos_factory/forge_broker/`).
3. Make `workflows/__init__.py` lazy for Temporal's `SandboxedWorkflowRunner` and upgrade `single_pr.py`, `worker.py`, and `executor.py` with heartbeats, seeded/patched workspaces, `PostgresPatchArtifactStore`, DB recording, blast-radius locks, and isolated archive PRs.
4. Wire `intake/app.py`, `index_service/service.py`, and `cli.py` (`register-repo`, `serve-intake`, `serve-worker`, `db-upgrade`).
5. Update and expand unit/integration tests across `tests/` (verified >= 90% coverage), verify `eidos delta verify DLT-2026-008` and `eidos drift --uncommitted --strict`, complete fresh read-only adversarial diff audit, apply delta, and push to CI.
