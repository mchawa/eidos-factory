---
type: tech/container
id: CNT-FACTORY-WORKFLOWS
title: "Temporal Durable Orchestration Workflows"
status: active
container_type: background_worker
runtime: "Python 3.11+ / Temporal SDK (MIT)"
source_path: "src/eidos_factory/workflows"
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
---
# Container: Temporal Durable Orchestration Workflows

## Architectural Boundary
Service-tier orchestration definitions running on Temporal (`temporalio`, MIT). Coordinates Option 1 Single-PR Draft Spec approval signals, Direct Mode execution, isolated Exploration (`EXP-*`) spikes, per-provider task-queue throttling with exponential backoff retries, deterministic lock release on exit, concrete zero-LLM-SDK `FactoryStageExecutor` execution, and periodic `eidos delta archive` maintenance.

## Public Surface
- `SinglePRTicketWorkflow`
- `DeltaArchiveWorkflow`
- `TicketWorkflowInput`
- `TicketWorkflowResult`
- `SpecApprovalSignal`
- `DeltaArchiveInput`
- `DeltaArchiveResult`
- `provider_task_queue`
- `build_retry_policy`
- `FactoryActivities`
- `StageExecutor`
- `StageRunOutput`
- `SandboxRunnerProtocol`
- `EidosVerifierProtocol`
- `LocalDockerSandboxRunner`
- `CliEidosVerifier`
- `StagedPatchArtifact`
- `PatchArtifactStore`
- `compute_artifact_digest`
- `HoldoutConfig`
- `FactoryStageExecutor`
- `verify_pinned_spec_approval`
- `build_workers`
- `run_workers`
