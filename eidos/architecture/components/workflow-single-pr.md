---
type: tech/component
id: CMP-WORKFLOW-SINGLE-PR
title: "Temporal Single-PR Ticket Workflow"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "src/eidos_factory/workflows/single_pr.py"
domain: DOM-ORCHESTRATION
---
# Component: Temporal Single-PR Ticket Workflow

## Responsibility
Defines the durable Temporal `SinglePRTicketWorkflow` coordinating Option 1 Planned Mode (Draft Spec PR + hash-checked approval signal), Direct Mode, and isolated Exploration (`EXP-*`) spikes, with `TicketWorkflowInput` carrying ticket `body` and `priority`, per-provider task-queue throttling, and guaranteed `delta_locks` release in `finally`.

## Public Surface
- `SinglePRTicketWorkflow`
- `TicketWorkflowInput`
- `TicketWorkflowResult`
- `SpecApprovalSignal`
- `DraftSpecPlan`
- `LockAttemptResult`
- `BuildVerifyOutcome`
- `ReviewOutcome`
- `PublishOutcome`
- `provider_task_queue`
- `build_retry_policy`
