---
type: tech/container
id: CNT-FACTORY-INTAKE
title: "Ticket & Forge Webhook Intake HTTP Server"
status: active
container_type: service
runtime: "Python 3.11+ / Starlette / Uvicorn"
source_path: "src/eidos_factory/intake"
domain: DOM-ORCHESTRATION
tier: presentation

contracts:
  provides:
    - "CTR-FACTORY-INTAKE-API"
  consumes: []
---
# Container: Ticket & Forge Webhook Intake HTTP Server

## Architectural Boundary
Presentation-tier ASGI HTTP server accepting Bearer-authenticated ticket submissions (`POST /v1/tickets`) and bounded, signature/token-verified GitHub and GitLab approval webhooks (`POST /webhooks/github`, `POST /webhooks/gitlab`), dispatching durable workflows into Temporal.

## Public Surface
- `create_intake_app`
- `TemporalTicketDispatcher`
- `TicketDispatcher`
- `ApprovalTargetResolver`
- `StoreApprovalResolver`
- `DuplicateTicketError`
- `DispatchUnavailableError`
- `TicketSubmission`
- `DispatchReceipt`
- `DEFAULT_MAX_TICKET_BYTES`
- `DEFAULT_MAX_WEBHOOK_BYTES`
