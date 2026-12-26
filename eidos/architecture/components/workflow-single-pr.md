---
type: tech/component
id: CMP-WORKFLOW-SINGLE-PR
title: "Temporal Single-PR Ticket Workflow"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "apps/worker/src/eidos_factory/workflows/single_pr.py"
domain: DOM-ORCHESTRATION
---
# Component: Temporal Single-PR Ticket Workflow

## Responsibility
Defines the durable Temporal `SinglePRTicketWorkflow` coordinating Option 1 Planned Mode (Draft Spec PR carrying `delta_path` + hash-checked approval signal with bounded rejected-approval buffer), Direct Mode, and isolated Exploration (`EXP-*`) spikes, with `TicketWorkflowInput` carrying ticket `body`, `priority`, and `reviewer_provider`, per-provider task-queue throttling (routing independent reviews to `reviewer_provider` when set), activity heartbeat timeouts, separated `publish_commit_statuses` after `publish_and_mark_ready` keeping `release_on_exit = False`, and guaranteed `delta_locks` release in `finally` on failure/timeout/cancel.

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
