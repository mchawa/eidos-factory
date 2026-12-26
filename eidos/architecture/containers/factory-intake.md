---
type: tech/container
id: CNT-FACTORY-INTAKE
title: "Ticket & Forge Webhook Intake HTTP Server"
status: active
container_type: service
runtime: "Python 3.14 / Starlette / Uvicorn"
source_path: "apps/intake/src/eidos_factory/intake"
domain: DOM-ORCHESTRATION
tier: presentation

contracts:
  provides:
    - "CTR-FACTORY-INTAKE-API"
  consumes: []
---
# Container: Ticket & Forge Webhook Intake HTTP Server

## Architectural Boundary
Presentation-tier ASGI HTTP server accepting Bearer-authenticated ticket submissions (`POST /v1/tickets`, enforcing the shared PostgreSQL circuit breaker via `CircuitBreakerOpenError` -> HTTP `503`, persisted via `upsert_ticket` with cross-repo collision protection and `WorkflowIDReusePolicy.REJECT_DUPLICATE`) and bounded, signature/token-verified GitHub and GitLab approval and PR-closed/merged webhooks (`POST /webhooks/github`, `POST /webhooks/gitlab`), dispatching durable workflows into Temporal, persisting approvals across both initial and retried (`-attempt-N`) workflow IDs, and releasing `delta_locks` on PR merge/close.

## Public Surface
- `create_intake_app`
- `TemporalTicketDispatcher`
- `TicketDispatcher`
- `ApprovalTargetResolver`
- `StoreApprovalResolver`
- `DuplicateTicketError`
- `DispatchUnavailableError`
- `CircuitBreakerOpenError`
- `TicketSubmission`
- `DispatchReceipt`
- `DEFAULT_MAX_TICKET_BYTES`
- `DEFAULT_MAX_WEBHOOK_BYTES`
