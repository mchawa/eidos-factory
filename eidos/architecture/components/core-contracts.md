---
type: tech/component
id: CMP-CORE-CONTRACTS
title: "Cross-Service Temporal & Index Contracts"
container: CNT-FACTORY-CONTRACTS
status: active
source_path:
  - "packages/factory-core/src/factory_core/contracts/workflows.py"
  - "packages/factory-core/src/factory_core/contracts/index.py"
domain: DOM-ORCHESTRATION
---
# Component: Cross-Service Temporal & Index Contracts

## Responsibility
Provides canonical, `temporalio`-free workflow/signal DTOs, registered name constants, task-queue slugging, and Eidos index error/protocol definitions shared between `intake`, `console_api`, `index_service`, and `worker`.

## Key Responsibilities & Collaborators
- **Primary Role**: Single source of truth for cross-service Temporal wire contracts and read-only index errors/protocols.
- **Collaborators**: Imported by `CMP-INTAKE-HTTP-APP`, `CMP-CONSOLE-API-APP`, `CMP-INDEX-SERVICE-CLIENT`, `CMP-WORKFLOW-SINGLE-PR`, `CMP-WORKFLOW-ARCHIVE`, `CMP-WORKFLOW-WAVE-MERGE`, `CMP-WORKFLOW-STAGE-EXECUTOR`, and `CMP-FACTORY-CLI-APP`.

## Public Surface
- `SINGLE_PR_WORKFLOW_NAME`
- `DELTA_ARCHIVE_WORKFLOW_NAME`
- `WAVE_MERGE_WORKFLOW_NAME`
- `APPROVE_SPEC_SIGNAL_NAME`
- `provider_task_queue`
- `WorkflowMode`
- `WorkflowStatus`
- `WaveMergeState`
- `TicketWorkflowInput`
- `SpecApprovalSignal`
- `DraftSpecPlan`
- `LockAttemptResult`
- `BuildVerifyOutcome`
- `ReviewOutcome`
- `PublishOutcome`
- `TicketWorkflowResult`
- `DeltaArchiveInput`
- `DeltaArchiveResult`
- `WaveMergeInput`
- `WaveCandidateSelection`
- `WaveMergeOutcome`
- `ContextTier`
- `BlastConfidence`
- `IndexServiceError`
- `IndexBlastRadiusProtocol`
- `validate_index_service_url`

## Design Constraints & Operational Notes
- **Zero `temporalio` imports**: `tests/test_no_cross_service_imports.py` AST-verifies zero `temporalio` imports across `factory_core/contracts/`.
- **`build_retry_policy` stays in `worker`**: constructing `temporalio.common.RetryPolicy` remains in `apps/worker/src/worker/workflows/single_pr.py`.
- **Wire parity**: `apps/worker/tests/test_workflows.py` verifies Temporal JSON round-trip compatibility and registered class/signal name equality.
