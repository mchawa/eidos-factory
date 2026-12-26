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
Implements the ASGI HTTP server (`GET /healthz` reporting `setup_completed`, Bearer-authenticated `POST /v1/tickets` with dynamic PostgreSQL `provider_configs` validation, optional `provider`/`model` auto-resolution via `allocation_rules`, `domain_tag`, `labels`, and `agent_overrides`, plus `setup_completed=false` `503` guard, and size-bounded `POST /webhooks/github` + `POST /webhooks/gitlab` resolving enabled `RepoRecord` forge brokers dynamically from PostgreSQL — allowing GitLab `Push Hook` events without requiring non-empty `allowed_approvers` — and wiring optional `index_service_url` into `create_intake_app` so verified default-branch GitHub `push` and GitLab `Push Hook` events parsed via `ForgeBroker.verify_and_parse_push` dispatch idempotent non-blocking `POST /v1/repos/{repo_id}/index-snapshot/rebuild` requests authenticated with `FACTORY_API_TOKEN`, failing open if `index-service` is unreachable) and `TemporalTicketDispatcher` (enforcing persistent PostgreSQL circuit-breaker dispatch gating, `upsert_ticket` cross-repo guard, `WorkflowIDReusePolicy.REJECT_DUPLICATE`, approval persistence across `-attempt-N` workflows, and PR-closed/merged lock release).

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
