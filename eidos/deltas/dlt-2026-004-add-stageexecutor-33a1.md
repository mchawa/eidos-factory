---
type: delta/mutation
id: DLT-2026-004-ADD-STAGEEXECUTOR-33A1
title: "Add StageExecutor, holdout gate, DB approval index, readiness metrics, and concurrency ramp"
status: applied
intent:
  kind: feature
  motivation: "Deliver Phase 4 concurrency ramp readiness: concrete zero-LLM-SDK FactoryStageExecutor enforcing SHA-pinned Draft PR Option 1 re-hashing and patch_sha256 artifact integrity, out-of-repo holdout verification gate, PostgreSQL migration 002 (partial unique awaiting-approval index + metric columns), readiness metrics + 5->25->100->500->1000 ramp gate + WaveCircuitBreaker, CLI metrics/serve-worker commands, and synthetic 100-ticket mixed-wave simulation."
mutations:
  - operation: add
    target: CNT-FACTORY-METRICS
    details: "Add core container CNT-FACTORY-METRICS owning src/eidos_factory/metrics with DEC-METRICS-RAMP-GATE-PURE."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/metrics"
        status: "active"
        tier: "core"
        decisions.id:
          - "DEC-METRICS-RAMP-GATE-PURE"
  - operation: add
    target: CMP-METRICS-RAMP-GATE
    details: "Add readiness metrics, CONCURRENCY_RAMP_LADDER evaluator, and WaveCircuitBreaker in src/eidos_factory/metrics/ramp.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/metrics/ramp.py"
        container: "CNT-FACTORY-METRICS"
      body:
        contains:
          - "evaluate_ramp_gate"
          - "WaveCircuitBreaker"
  - operation: add
    target: CMP-GATEKEEPER-HOLDOUT
    details: "Add out-of-repo holdout suite runner in src/eidos_factory/gatekeeper/holdout.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/gatekeeper/holdout.py"
        container: "CNT-FACTORY-GATEKEEPER"
      body:
        contains:
          - "run_holdout_suite"
  - operation: add
    target: CMP-WORKFLOW-STAGE-EXECUTOR
    details: "Add FactoryStageExecutor, LocalDockerSandboxRunner, CliEidosVerifier, PatchArtifactStore, and verify_pinned_spec_approval in src/eidos_factory/workflows/executor.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/workflows/executor.py"
        container: "CNT-FACTORY-WORKFLOWS"
      body:
        contains:
          - "FactoryStageExecutor"
          - "verify_pinned_spec_approval"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Register CNT-FACTORY-METRICS in C4 Level 2 container table."
    expect:
      body:
        contains:
          - "CNT-FACTORY-METRICS"
  - operation: modify
    target: CNT-FACTORY-GATEKEEPER
    details: "Expose HoldoutSuiteResult and run_holdout_suite on CNT-FACTORY-GATEKEEPER Public Surface."
    expect:
      body:
        contains:
          - "HoldoutSuiteResult"
          - "run_holdout_suite"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Expose StageExecutor concrete wiring and record DEC-WORKFLOWS-PINNED-HEAD-ARTIFACT-STORE on CNT-FACTORY-WORKFLOWS."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-WORKFLOWS-PINNED-HEAD-ARTIFACT-STORE"
      body:
        contains:
          - "FactoryStageExecutor"
          - "PatchArtifactStore"
          - "verify_pinned_spec_approval"
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Document idempotent DDL migration 002_approval_index_and_metrics.sql (partial unique awaiting_spec_approval index and readiness metric columns); DDL-only for now while repository tie-break stays as defense-in-depth for pre-002 DBs."
    expect:
      body:
        contains:
          - "002_approval_index_and_metrics.sql"
          - "uq_tickets_awaiting_approval_pr"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Reconcile CNT-FACTORY-CLI Public Surface to include spec_hash, serve_intake, serve_index, metrics_cmd, and serve_worker."
    expect:
      body:
        contains:
          - "metrics_cmd"
          - "serve_worker"
          - "serve_intake"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Expose metrics_cmd and serve_worker on CMP-FACTORY-CLI-APP Public Surface."
    expect:
      body:
        contains:
          - "metrics_cmd"
          - "serve_worker"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.5.0 documenting eidos-factory metrics and eidos-factory serve-worker flags and exit codes."
    expect:
      frontmatter:
        version: "0.5.0"
      body:
        contains:
          - "eidos-factory metrics --input"
          - "eidos-factory serve-worker"
          - "--dry-run"
  - operation: add
    target: CAP-CONCURRENCY-RAMP
    details: "Add CAP-CONCURRENCY-RAMP under DOM-ORCHESTRATION binding five Phase 4 readiness, holdout, pinned-hash, circuit-breaker, and 100-ticket wave invariants."
    expect:
      frontmatter:
        domain: "DOM-ORCHESTRATION"
        version: "0.1.0"
        business.policies:
          - "eidos/policies/zero-llm-sdks.md"
        technical.containers:
          - "CNT-FACTORY-METRICS"
          - "CNT-FACTORY-GATEKEEPER"
          - "CNT-FACTORY-WORKFLOWS"
        technical.invariants.id:
          - "INV-METRICS-RAMP-GATE"
          - "INV-CIRCUIT-BREAKER-TRIPS"
          - "INV-GATEKEEPER-HOLDOUT-OUT-OF-REPO"
          - "INV-EXECUTOR-LIVE-SPEC-HASH"
          - "INV-SCALE-100-TICKET-WAVE"
  - operation: add
    target: INV-METRICS-RAMP-GATE
    details: "Bind INV-METRICS-RAMP-GATE to tests/test_metrics_ramp.py::test_readiness_metrics_and_ramp_gate."
    expect:
      frontmatter:
        rule: "CONCURRENCY_RAMP_LADDER"
        test_binding: "tests/test_metrics_ramp.py::test_readiness_metrics_and_ramp_gate"
  - operation: add
    target: INV-CIRCUIT-BREAKER-TRIPS
    details: "Bind INV-CIRCUIT-BREAKER-TRIPS to tests/test_metrics_ramp.py::test_wave_circuit_breaker_transitions."
    expect:
      frontmatter:
        rule: "half_open"
        test_binding: "tests/test_metrics_ramp.py::test_wave_circuit_breaker_transitions"
  - operation: add
    target: INV-GATEKEEPER-HOLDOUT-OUT-OF-REPO
    details: "Bind INV-GATEKEEPER-HOLDOUT-OUT-OF-REPO to tests/test_holdout.py::test_holdout_gate_isolation_and_execution."
    expect:
      frontmatter:
        rule: "suite_dir"
        test_binding: "tests/test_holdout.py::test_holdout_gate_isolation_and_execution"
  - operation: add
    target: INV-EXECUTOR-LIVE-SPEC-HASH
    details: "Bind INV-EXECUTOR-LIVE-SPEC-HASH to tests/test_executor.py::test_stage_executor_lifecycle_and_tamper_rejection."
    expect:
      frontmatter:
        rule: "evaluate_spec_approval"
        test_binding: "tests/test_executor.py::test_stage_executor_lifecycle_and_tamper_rejection"
  - operation: add
    target: INV-SCALE-100-TICKET-WAVE
    details: "Bind INV-SCALE-100-TICKET-WAVE to tests/test_scale_ramp.py::test_100_ticket_mixed_wave_and_ramp_simulation."
    expect:
      frontmatter:
        rule: "100-ticket"
        test_binding: "tests/test_scale_ramp.py::test_100_ticket_mixed_wave_and_ramp_simulation"
vcs:
  branch: main
  base_commit: 1c87c1cc2fe1152a7994e1032f1bdef1e53ecb01
---
# SpecDelta: Add StageExecutor, holdout gate, DB approval index, readiness metrics, and concurrency ramp

## Problem Statement
Phase 3 delivered runnable intake and index HTTP services, Temporal worker builders, wave bisection, and Docker Compose / Kustomize manifests, but lacked a concrete zero-LLM-SDK `StageExecutor` enforcing SHA-pinned Draft PR Option 1 re-hashing and `patch_sha256` artifact integrity, an out-of-repo holdout verification gate, PostgreSQL migration `002` adding the partial unique awaiting-approval index and readiness columns, readiness metric / concurrency ramp (`5 -> 25 -> 100 -> 500 -> 1000`) & circuit-breaker evaluators, CLI commands (`metrics`, `serve-worker`), and a 100-ticket mixed-wave simulation test.

## Proposed Specification Changes
- Add core container `CNT-FACTORY-METRICS` (`DEC-METRICS-RAMP-GATE-PURE`) and component `CMP-METRICS-RAMP-GATE` (`src/eidos_factory/metrics/ramp.py`).
- Add `CMP-GATEKEEPER-HOLDOUT` (`src/eidos_factory/gatekeeper/holdout.py`) and export it from `CNT-FACTORY-GATEKEEPER`.
- Add `CMP-WORKFLOW-STAGE-EXECUTOR` (`src/eidos_factory/workflows/executor.py`) and export it from `CNT-FACTORY-WORKFLOWS` (`DEC-WORKFLOWS-PINNED-HEAD-ARTIFACT-STORE`).
- Update `CNT-FACTORY-DB` for idempotent DDL-only migration `src/eidos_factory/db/migrations/002_approval_index_and_metrics.sql` (without altering `db/repository.py` tie-break defense-in-depth).
- Reconcile `CNT-FACTORY-CLI` and `CMP-FACTORY-CLI-APP` Public Surfaces and bump `CTR-FACTORY-CLI` to `0.5.0` for `eidos-factory metrics` and `eidos-factory serve-worker`.
- Register `CNT-FACTORY-METRICS` in `ARCH-EIDOS-FACTORY` and add `CAP-CONCURRENCY-RAMP` (`DOM-ORCHESTRATION`) with five test-bound invariants.

## Implementation Plan
1. **DB Migration (`CNT-FACTORY-DB`)**: Add `src/eidos_factory/db/migrations/002_approval_index_and_metrics.sql` with `CREATE UNIQUE INDEX IF NOT EXISTS uq_tickets_awaiting_approval_pr ON tickets (repo_id, pr_number) WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL` and `ALTER TABLE tickets ADD COLUMN IF NOT EXISTS` for `gate_passed_at TIMESTAMPTZ`, `merged_at TIMESTAMPTZ`, `missed_conflict BOOLEAN NOT NULL DEFAULT FALSE`, and `reverted BOOLEAN NOT NULL DEFAULT FALSE` (document duplicate-row cleanup prerequisite for existing DBs). Mount `002_approval_index_and_metrics.sql` in `deploy/compose/docker-compose.yml` `(body-only; no spec mutation)`.
2. **Metrics, Ramp Gate & Circuit Breaker (`CNT-FACTORY-METRICS` / `CMP-METRICS-RAMP-GATE`)**: Add `src/eidos_factory/metrics/{__init__.py,ramp.py}` implementing `CONCURRENCY_RAMP_LADDER`, `TicketMetricSample`, `ReadinessMetrics`, `RampThresholds`, `RampDecision`, `compute_readiness_metrics`, `evaluate_ramp_gate`, and `WaveCircuitBreaker`.
3. **Out-of-Repo Holdout Gate (`CNT-FACTORY-GATEKEEPER` / `CMP-GATEKEEPER-HOLDOUT`)**: Add `src/eidos_factory/gatekeeper/holdout.py` and re-export `HoldoutSuiteResult` and `run_holdout_suite` from `src/eidos_factory/gatekeeper/__init__.py` (stripping ambient secrets and rejecting `suite_dir` equal to or inside `workspace_dir`).
4. **Live StageExecutor (`CNT-FACTORY-WORKFLOWS` / `CMP-WORKFLOW-STAGE-EXECUTOR`)**: Add `src/eidos_factory/workflows/executor.py` and re-export from `src/eidos_factory/workflows/__init__.py`, keeping zero LLM SDK dependencies (`POL-ZERO-LLM-SDKS`) and zero forge tokens inside sandboxes:
   - `verify_pinned_spec_approval` fetches `delta_path` strictly at `expected_head_sha` (rejecting empty/branch refs) and evaluates `evaluate_spec_approval`; push-time freshness relies on `ForgeBroker.push_and_mark_ready`'s `live_sha != expected_head_sha` guard (no breaking change to `ForgeBroker`).
   - In `direct` mode (`spec_id is None`, `pr_number is None`, `expected_contract_hash == ""`), Option 1 spec re-hashing is skipped while protected-path checks, `CliEidosVerifier`, optional holdout suite, independent read-only review, and `patch_sha256` integrity checks remain mandatory.
   - `PatchArtifactStore` persists verified `FileChange` payloads + metadata keyed by `patch_sha256` on a configured shared directory (failing closed on missing or mismatched digest before `publish_and_mark_ready`).
   - `CliEidosVerifier` strips ambient secrets (forge tokens, DB DSNs, API keys) before running `eidos` CLI (`shell=False`); `run_delta_archive` invokes `eidos delta archive --keep-recent <N> --json` (respecting default `--explorations`) and reads `res["deltas"]["archived_count"]`.
5. **CLI & Docs (`CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI`)**: Add:
   - `eidos-factory metrics --input PATH [--current-concurrency N] [--min-samples N] [--min-merge-rate FLOAT] [--fail-on-rollback] [--json]` reading JSON array of `TicketMetricSample` objects, exiting `0` (`2` only on `rollback` with `--fail-on-rollback`; `1` on invalid input).
   - `eidos-factory serve-worker [--config PATH] [--repo PATH] [--database-url-env ENV] [--artifact-dir PATH] [--max-control-activities N] [--dry-run]` printing queue topology JSON on `--dry-run` or failing closed on invalid config / missing `DATABASE_URL` / missing forge token / missing provider `apiKeyEnv` when launching live workers.
   - Update `README.md` `(body-only; no spec mutation)` with migration `002` and Phase 4 CLI commands.
6. **Tests & Phase 3 Carry-Overs**: Add `tests/test_metrics_ramp.py`, `tests/test_holdout.py`, `tests/test_executor.py` (including AST zero-LLM-SDK check on `executor.py` and static DDL check on `002_approval_index_and_metrics.sql`), and `tests/test_scale_ramp.py`; extend `tests/test_cli.py` `(no spec mutation)` for `serve-intake` `repos` lookup / missing repo exit `1` plus `metrics`/`serve-worker`, and `tests/test_deploy_manifests.py` `(no spec mutation)` for `intake-egress`/`index-service-egress` rules and Compose `002` mount. Maintain >=90% total coverage (`pyproject.toml`).

## Non-Goals
- No internal bare Git remote (deferred per `DEC-SYS-FORGE-GITHUB-GITLAB`).
- No breaking change to `ForgeBroker` protocol (live branch-head lookup deferred; pinned-SHA fetch + `push_and_mark_ready` SHA guard enforced).
- No live Kubernetes cluster, PostgreSQL, Temporal, Docker daemon, or model provider API calls in this environment.
- No enabling `wave_auto` or `direct_mode_auto` by default (`mergePolicy.mode` remains `human`).
- No LLM SDK dependencies (`POL-ZERO-LLM-SDKS`) and no modifications to `mchawa/eidos`.
