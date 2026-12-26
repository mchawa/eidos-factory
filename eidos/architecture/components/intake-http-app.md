---
type: tech/component
id: CMP-INTAKE-HTTP-APP
title: "Starlette Intake & Webhook ASGI App"
container: CNT-FACTORY-INTAKE
status: active
source_path:
  - "apps/intake/src/intake/api/app.py"
  - "apps/intake/src/intake/services/dispatcher.py"
domain: DOM-ORCHESTRATION
---
# Component: Starlette Intake & Webhook ASGI App

## Responsibility
Implements the ASGI HTTP server (`GET /healthz`, Bearer-authenticated `POST /v1/tickets`, and size-bounded `POST /webhooks/github` + `POST /webhooks/gitlab` handling both Option 1 approval signals and PR-closed/merged `delta_locks` release) and `TemporalTicketDispatcher` (enforcing persistent PostgreSQL circuit-breaker dispatch gating via `CircuitBreakerOpenError` -> HTTP `503`, persisting `tickets` rows via `upsert_ticket` with cross-repo `ticket_id` collision guard, enforcing `WorkflowIDReusePolicy.REJECT_DUPLICATE`, propagating `reviewer_provider`, handling `NOT_FOUND`/`FAILED_PRECONDITION` signals idempotently, and matching both `ticket-{repo_id}-{ticket_id}` and retried `ticket-{repo_id}-{ticket_id}-attempt-{n}` workflow IDs when persisting `record_ticket_approval` and `audit_events` in PostgreSQL).

## Public Surface
- `DEFAULT_MAX_TICKET_BYTES`
- `DEFAULT_MAX_WEBHOOK_BYTES`
- `TicketSubmission`
- `DispatchReceipt`
- `DuplicateTicketError`
- `DispatchUnavailableError`
- `CircuitBreakerOpenError`
- `ApprovalTargetResolver`
- `StoreApprovalResolver`
- `TicketDispatcher`
- `TemporalTicketDispatcher`
- `create_intake_app`
