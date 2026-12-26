---
type: tech/container
id: CNT-FACTORY-INTAKE
title: "Ticket & Forge Webhook Intake HTTP Server"
status: active
container_type: service
runtime: "Python 3.14 / Starlette / Uvicorn"
source_path: "apps/intake/src/intake"
domain: DOM-ORCHESTRATION
tier: presentation

contracts:
  provides:
    - "CTR-FACTORY-INTAKE-API"
  consumes: []
---
# Container: Ticket & Forge Webhook Intake HTTP Server

## Architectural Boundary
Presentation-tier ASGI HTTP server resolving enabled repositories, forge webhook brokers, allowed providers (`provider_configs`), and `spec_approval` settings dynamically from PostgreSQL 18 (booting cleanly when `setup_completed=false` and rejecting ticket submissions with `503` until setup completes). Accepts Bearer-authenticated ticket submissions (`POST /v1/tickets`, supporting optional `provider`/`model` auto-resolved from `allocation_rules`, `domain_tag`, `labels`, and `agent_overrides`, enforcing the shared PostgreSQL circuit breaker via `CircuitBreakerOpenError` -> HTTP `503`, persisted via `upsert_ticket` with cross-repo collision protection and `WorkflowIDReusePolicy.REJECT_DUPLICATE`) and bounded, signature/token-verified GitHub and GitLab approval and PR-closed/merged webhooks (`POST /webhooks/github`, `POST /webhooks/gitlab`), dispatching durable workflows into Temporal, persisting approvals across both initial and retried (`-attempt-N`) workflow IDs, and releasing `delta_locks` on PR merge/close.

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
