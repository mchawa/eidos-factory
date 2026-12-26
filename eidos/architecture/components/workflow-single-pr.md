---
type: tech/component
id: CMP-WORKFLOW-SINGLE-PR
title: "Temporal Single-PR Ticket Workflow"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "apps/worker/src/worker/workflows/single_pr.py"
domain: DOM-ORCHESTRATION
---
# Component: Temporal Single-PR Ticket Workflow

## Responsibility
Defines the durable Temporal `SinglePRTicketWorkflow` coordinating an optional `triage_ticket` stage, Option 1 Planned Mode (Draft Spec PR carrying `delta_path` + hash-checked approval signal with bounded rejected-approval buffer), Direct Mode, and isolated Exploration (`EXP-*`) spikes. Calls `resolve_stage_agent` before every stage (`triage`, `research`, `plan`, `build`, `review`) to snapshot versioned agent profiles and route `review_changes` to the resolved reviewer agent's provider queue (avoiding `reviewer_provider` shadowing), with activity heartbeat timeouts, separated `publish_commit_statuses` after `publish_and_mark_ready` keeping `release_on_exit = False`, and guaranteed `delta_locks` release in `finally` on failure/timeout/cancel.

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
