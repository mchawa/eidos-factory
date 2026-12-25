---
type: tech/component
id: CMP-INTAKE-HTTP-APP
title: "Starlette Intake & Webhook ASGI App"
container: CNT-FACTORY-INTAKE
status: active
source_path: "src/eidos_factory/intake/app.py"
domain: DOM-ORCHESTRATION
---
# Component: Starlette Intake & Webhook ASGI App

## Responsibility
Implements the ASGI HTTP server (`GET /healthz`, Bearer-authenticated `POST /v1/tickets`, and size-bounded `POST /webhooks/github` + `POST /webhooks/gitlab`) and `TemporalTicketDispatcher` wiring verified requests into `SinglePRTicketWorkflow`.

## Public Surface
- `DEFAULT_MAX_TICKET_BYTES`
- `DEFAULT_MAX_WEBHOOK_BYTES`
- `TicketSubmission`
- `DispatchReceipt`
- `DuplicateTicketError`
- `DispatchUnavailableError`
- `ApprovalTargetResolver`
- `StoreApprovalResolver`
- `TicketDispatcher`
- `TemporalTicketDispatcher`
- `create_intake_app`
