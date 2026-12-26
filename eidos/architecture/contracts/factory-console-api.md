---
type: tech/contract
id: CTR-FACTORY-CONSOLE-API
title: "Eidos Factory Console Ops HTTP API Contract"
status: active
version: "0.2.0"
container: CNT-FACTORY-CONSOLE-API
specification_file: "apps/console-api/src/eidos_factory/console_api/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory Console Ops HTTP API Contract

## Endpoints
- `GET /healthz` — liveness and backend subsystem health (`github_enabled`, `gitlab_enabled`, `index_enabled`, `circuit_breaker_state`).
- `GET /v1/overview` — 14-state ticket funnel counts, active locks/waves summary, per-provider semaphore utilization, and PostgreSQL-backed circuit breaker status.
- `GET /v1/config` — sanitized `factory.yaml` configuration (repositories, providers with `api_key_env` names only, `spec_approval`, `merge_policy`, `protected_paths`, `runners`, `temporal`, `holdout`; never secret values).
- `GET /v1/metrics/readiness` — live Phase 4 readiness metrics and `evaluate_ramp_gate` recommendation (`5 -> 25 -> 100 -> 500 -> 1000`).
- `GET /v1/tickets` — filterable, paginated list of tickets (`state`, `mode`, `repo_id`, `q`, `limit`, `offset`).
- `POST /v1/tickets` — persist ticket row, start `SinglePRTicketWorkflow`, and append audit event (fails closed with `503` when the persistent PostgreSQL circuit breaker is open).
- `GET /v1/tickets/{ticket_id}` — detailed ticket view including `worker_runs`, `delta_locks`, child tickets, and scoped `audit_events`.
- `POST /v1/tickets/{ticket_id}/approve-spec` — Option 1 in-console approval guarded by exact 64-hex `approved_contract_hash`, signaling Temporal `SinglePRTicketWorkflow.approve_spec`, optionally posting Forge status, and recording an audit event.
- `POST /v1/tickets/{ticket_id}/cancel` — cancel active Temporal workflow, release `delta_locks`, transition ticket to `cancelled`, and append audit event.
- `POST /v1/tickets/{ticket_id}/retry` — retry `failed`, `blocked`, or `cancelled` ticket (respecting the persistent PostgreSQL circuit breaker), incrementing `attempts`, starting a fresh Temporal run, and appending an audit event.
- `POST /v1/tickets/{ticket_id}/release-locks` — operator override releasing active `delta_locks` for a ticket with audit logging.
- `POST /v1/tickets/{ticket_id}/flags` — update `missed_conflict` and/or `reverted` readiness flags (`reverted` permitted only on `merged` tickets) with audit logging.
- `GET /v1/locks` — active `delta_locks`, computed blocking edges (`blocked_ticket_id -> blocking_ticket_id`), and hot-entity contention rankings.
- `GET /v1/waves` — list `wave_batches` with member ticket summaries and bisection metadata.
- `POST /v1/waves/run` — trigger `WaveMergeWorkflow` for a target repository (respecting the persistent PostgreSQL circuit breaker, returning `202` with `WaveTriggerReceipt` and recording an audit event).
- `POST /v1/blast-radius` — live AST/spec blast-radius preview via `index-service` or local `ReadOnlyIndexService` annotated with active `delta_locks` collisions.
- `GET /v1/circuit-breaker` — inspect PostgreSQL-persisted `circuit_breaker_state` (`PersistentCircuitBreaker`) and rolling failure rate.
- `POST /v1/circuit-breaker/trip` — manually open the shared PostgreSQL circuit breaker to pause new dispatches across `console-api`, `intake`, and `worker` (audited).
- `POST /v1/circuit-breaker/reset` — reset the shared PostgreSQL circuit breaker to `closed` (audited).
- `POST /v1/maintenance/archive` — trigger `DeltaArchiveWorkflow` with `repo_id` and `keep_recent` (audited).
- `GET /v1/audit-events` — filterable, paginated append-only `audit_events` log.
- `GET /v1/events/stream` — Bearer-authenticated Server-Sent Events (`text/event-stream`) emitting live cross-replica overview and audit notifications bridged from PostgreSQL `LISTEN/NOTIFY`.
