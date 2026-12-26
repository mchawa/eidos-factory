---
type: tech/container
id: CNT-FACTORY-WORKFLOWS
title: "Temporal Durable Orchestration Workflows"
status: active
container_type: background_worker
runtime: "Python 3.14 / Temporal SDK (MIT)"
source_path: "apps/worker/src/worker"
domain: DOM-ORCHESTRATION
tier: service

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-WORKFLOWS-PINNED-HEAD-ARTIFACT-STORE
    title: "SHA-Pinned Draft PR Spec Re-Hashing and Digest-Keyed Patch Artifact Staging"
    decision: "Verify Draft PR SpecDelta contract hashes strictly at the pinned head SHA (verify_pinned_spec_approval) with push-time freshness enforced by ForgeBroker.push_and_mark_ready, and stage verified patch payloads across Temporal activities in PatchArtifactStore keyed strictly by SHA-256."
    rationale: "Closes stale-head and Stage 2 spec-tampering windows without breaking the existing ForgeBroker interface or embedding LLM SDKs in control-plane workers."
    rejected_alternatives:
      - option: "Pass raw multi-megabyte patches through Temporal workflow history payloads"
        reason_rejected: "Bloats Temporal event history and degrades replay latency at 1,000+ concurrent tickets."
      - option: "Fetch Draft PR SpecDelta using a mutable branch name ref"
        reason_rejected: "Introduces a TOCTOU race if the branch advances after approval."
  - id: DEC-WORKFLOWS-POSTGRES-STAGED-ARTIFACTS
    title: "Shared PostgreSQL Patch Artifact Staging and PEP 562 Lazy Workflow Package Exports"
    decision: "Default multi-pod worker deployments to PostgresPatchArtifactStore (backed by the staged_artifacts table) implementing PatchArtifactStoreProtocol alongside FilesystemPatchArtifactStore for single-node local use, and expose activity/executor symbols from worker/__init__.py via PEP 562 lazy __getattr__ so Temporal SandboxedWorkflowRunner imports workflow modules without pulling subprocess or httpx into the sandbox."
    rationale: "Allows builder, reviewer, and publisher activities to execute on different Kubernetes worker pods without shared PVC filesystem mounts while keeping Temporal workflow replay strictly deterministic inside SandboxedWorkflowRunner."
    rejected_alternatives:
      - option: "Require ReadWriteMany PVC mounts across all worker pods"
        reason_rejected: "Adds cluster storage operational burden when PostgreSQL already provides transactional shared persistence."
      - option: "Disable Temporal workflow sandboxing via UnsandboxedWorkflowRunner"
        reason_rejected: "Loses deterministic replay validation guards for Temporal workflows."
---
# Container: Temporal Durable Orchestration Workflows

## Architectural Boundary
Service-tier orchestration definitions running on Temporal (`temporalio`, MIT). Coordinates Option 1 Single-PR Draft Spec approval signals, Direct Mode execution, isolated Exploration (`EXP-*`) spikes, per-provider task-queue throttling (including routing independent reviews to the configured reviewer provider queue) with exponential backoff retries and activity heartbeats, deterministic lock release on exit (preserving locks after PR publish for PR-closed/merged webhook release), concrete zero-LLM-SDK `FactoryStageExecutor` execution, end-to-end disjoint wave merging and binary bisection (`WaveMergeWorkflow` + `GitWaveMergeDriver`), and periodic `eidos delta archive` maintenance. Package-level `__init__.py` eagerly imports only sandbox-safe workflow modules (`workflows/archive.py`, `workflows/single_pr.py`, `workflows/wave_merge.py`) and lazily loads I/O executor/driver/worker modules under `activities/` and `services/` via PEP 562 `__getattr__` so Temporal's `SandboxedWorkflowRunner` imports `SinglePRTicketWorkflow`, `DeltaArchiveWorkflow`, and `WaveMergeWorkflow` cleanly.

To maintain strict zero peer-service coupling (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`), the `worker` image omits `eidos-factory-index-service` and queries `index-service` over HTTP via `HttpIndexBlastRadiusClient` when `--index-service-url` / `INDEX_SERVICE_URL` is configured (falling back to local `ReadOnlyIndexService` when installed, or emitting a warning and locking direct targets only when neither is configured).

## Public Surface
- `SinglePRTicketWorkflow`
- `DeltaArchiveWorkflow`
- `WaveMergeWorkflow`
- `TicketWorkflowInput`
- `TicketWorkflowResult`
- `SpecApprovalSignal`
- `DraftSpecPlan`
- `LockAttemptResult`
- `BuildVerifyOutcome`
- `ReviewOutcome`
- `PublishOutcome`
- `WorkflowMode`
- `WorkflowStatus`
- `DeltaArchiveInput`
- `DeltaArchiveResult`
- `WaveMergeInput`
- `WaveCandidateSelection`
- `WaveMergeOutcome`
- `WaveMergeState`
- `provider_task_queue`
- `build_retry_policy`
- `FactoryActivities`
- `StageExecutor`
- `StageRunOutput`
- `SandboxRunnerProtocol`
- `EidosVerifierProtocol`
- `LocalDockerSandboxRunner`
- `KubernetesStageSandboxRunner`
- `CliEidosVerifier`
- `StagedPatchArtifact`
- `PatchArtifactStoreProtocol`
- `PatchArtifactStore`
- `FilesystemPatchArtifactStore`
- `PostgresPatchArtifactStore`
- `compute_artifact_digest`
- `HoldoutConfig`
- `HttpIndexBlastRadiusClient`
- `IndexBlastRadiusProtocol`
- `FactoryStageExecutor`
- `GitWaveMergeDriver`
- `select_disjoint_wave_tickets`
- `run_wave_merge_batch`
- `verify_and_fetch_pinned_spec_approval`
- `verify_pinned_spec_approval`
- `build_workers`
- `run_workers`
