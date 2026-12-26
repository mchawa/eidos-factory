---
type: tech/contract
id: CTR-FACTORY-CONSOLE-API
title: "Eidos Factory Console Ops HTTP API Contract"
status: active
version: "0.3.0"
container: CNT-FACTORY-CONSOLE-API
specification_file: "apps/console-api/src/console_api/api/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory Console Ops HTTP API Contract

## Endpoints
- `GET /healthz` — liveness and backend subsystem health (`github_enabled`, `gitlab_enabled`, `index_enabled`, `circuit_breaker_state`).
- `GET /v1/overview` — 14-state ticket funnel counts, active locks/waves summary, per-provider lease utilization, and PostgreSQL-backed circuit breaker status.
- `GET /v1/config` — backwards-compatible sanitized live PostgreSQL-backed factory configuration (including `x_eidos.protected_paths`, env-var names only, zero secret values).
- `GET /v1/setup/status` — first-boot setup wizard completion status, entity counts, `allowed_secret_envs_restricted`, and `max_concurrency_ceiling`.
- `POST /v1/setup/complete` — atomically register initial repo, provider, default starter model, and mark `setup_completed=true` (audited).
- `GET /v1/secrets/allowed` — allowed secret environment variable names (`FACTORY_ALLOWED_SECRET_ENVS`) and `FACTORY_MAX_CONCURRENCY_CEILING` (never values).
- `GET /v1/settings` / `PUT /v1/settings` — read/update singleton `factory_settings` (audited and notified).
- `GET /v1/repos` / `POST /v1/repos` / `PUT /v1/repos/{repo_id}` / `DELETE /v1/repos/{repo_id}` — repository CRUD storing env-var credential references only.
- `GET /v1/providers` / `POST /v1/providers` / `PUT /v1/providers/{name}` / `DELETE /v1/providers/{name}` — model provider CRUD enforcing sandbox secret denylist, allowlist, and concurrency ceiling.
- `GET /v1/harnesses` / `PUT /v1/harnesses/{name}` — ACP harness (`goose`, `opencode`) defaults.
- `GET /v1/mcps` / `POST /v1/mcps` / `PUT /v1/mcps/{mcp_id}` / `DELETE /v1/mcps/{mcp_id}` — versioned HTTP-only MCP server CRUD enforcing `validate_mcp_url` (`allow_loopback` non-settable via API).
- `GET /v1/mcps/{mcp_id}/revisions` / `POST /v1/mcps/{mcp_id}/rollback` — immutable revision history and one-click rollback for MCP servers.
- `GET /v1/agents` / `POST /v1/agents` / `PUT /v1/agents/{agent_id}` / `DELETE /v1/agents/{agent_id}` — versioned agent profile CRUD with deny-by-default MCP tool bindings and read-only mutating-tool warnings.
- `GET /v1/agents/{agent_id}/revisions` / `POST /v1/agents/{agent_id}/rollback` — immutable revision history and one-click rollback for agent profiles.
- `GET /v1/agents/utilization` — live `runtime_leases` utilization across providers and agent profiles.
- `GET /v1/allocations` / `POST /v1/allocations` / `PUT /v1/allocations/{rule_id}` / `DELETE /v1/allocations/{rule_id}` — priority-ordered allocation rules CRUD validating stage-role parity.
- `POST /v1/allocations/preview` — simulate allocation rule matching for a hypothetical ticket across all 5 stages.
- `GET /v1/metrics/readiness` — live Phase 4 readiness metrics and `evaluate_ramp_gate` recommendation.
- `GET /v1/tickets` / `POST /v1/tickets` — list/filter tickets; submit ticket (supports optional auto-resolved `provider`/`model`, `domain_tag`, `labels`, `agent_overrides`).
- `GET /v1/tickets/{ticket_id}` — detailed ticket view including `worker_runs`, `delta_locks`, children, and scoped `audit_events`.
- `POST /v1/tickets/{ticket_id}/approve-spec` — Option 1 in-console approval guarded by exact 64-hex `approved_contract_hash`.
- `POST /v1/tickets/{ticket_id}/cancel` — cancel active Temporal workflow, release `delta_locks`, mark `cancelled`.
- `POST /v1/tickets/{ticket_id}/retry` — retry `failed`, `blocked`, or `cancelled` ticket against live DB providers.
- `POST /v1/tickets/{ticket_id}/release-locks` — operator override releasing active `delta_locks`.
- `POST /v1/tickets/{ticket_id}/flags` — update `missed_conflict` and/or `reverted` readiness flags.
- `GET /v1/locks` — active `delta_locks` contention graph and hot-entity rankings.
- `GET /v1/waves` / `POST /v1/waves/run` — list `wave_batches` and trigger `WaveMergeWorkflow`.
- `POST /v1/blast-radius` — live AST/spec blast-radius preview annotated with active `delta_locks` collisions.
- `GET /v1/circuit-breaker` / `POST /v1/circuit-breaker/trip` / `POST /v1/circuit-breaker/reset` — shared PostgreSQL circuit breaker controls.
- `POST /v1/maintenance/archive` — trigger `DeltaArchiveWorkflow`.
- `GET /v1/audit-events` — filterable, paginated append-only `audit_events` log.
- `GET /v1/events/stream` — Bearer-authenticated SSE stream bridged across replicas via PostgreSQL `LISTEN/NOTIFY`.
