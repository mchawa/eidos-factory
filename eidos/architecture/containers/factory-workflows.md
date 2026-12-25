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
---
# Container: Temporal Durable Orchestration Workflows

## Architectural Boundary
Service-tier orchestration definitions running on Temporal (`temporalio`, MIT). Coordinates Option 1 Single-PR Draft Spec approval signals, Direct Mode execution, isolated Exploration (`EXP-*`) spikes, per-provider task-queue throttling with exponential backoff retries, deterministic lock release on exit, and periodic `eidos delta archive` maintenance.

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
- `build_workers`
- `run_workers`
