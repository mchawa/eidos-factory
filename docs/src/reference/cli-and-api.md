# CLI & API Reference

!!! note "Canonical contracts live in `eidos/`"
    This page provides a quick index only. For authoritative flags, exit codes, status codes, and schemas, consult the living contracts and OpenAPI files:

    - CLI contract: [`CTR-FACTORY-CLI`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-cli.md)
    - Intake HTTP API contract: [`CTR-FACTORY-INTAKE-API`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-intake-api.md)
    - Console Ops HTTP API contract: [`CTR-FACTORY-CONSOLE-API`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-console-api.md)
    - OpenAPI 3.1.0 specs: [`intake/api/openapi.yaml`](https://github.com/mchawa/eidos-factory/blob/main/apps/intake/src/intake/api/openapi.yaml), [`console_api/api/openapi.yaml`](https://github.com/mchawa/eidos-factory/blob/main/apps/console-api/src/console_api/api/openapi.yaml)

## CLI Commands (`eidos-factory`)

| Command | Summary |
| :--- | :--- |
| `--version` | Display the installed `eidos-factory` version. |
| `info [--json]` | Show control-plane metadata (`config_backend: "postgresql"`, version, default harness, spec approval mode). |
| `spec-hash <DELTA_PATH> [--verify HASH]` | Compute or verify the canonical SHA-256 Option 1 contract hash (`mutations` + `expect`). |
| `db-upgrade [--revision REV] [--sql]` | Apply Alembic PostgreSQL migrations and idempotently seed first-boot defaults (or emit offline DDL with `--sql`). |
| `serve-intake ...` | Run the DB-driven Starlette ticket API and GitHub/GitLab webhook HTTP server (`:8080`, returns `503` while `setup_completed=false`). |
| `serve-console-api ...` | Run the dedicated Control-Plane Operator Console Ops API (`:8082`) with Setup Wizard, CRUD, revision history/rollback, allocation simulator, SSE, and audited controls. |
| `serve-index ...` | Run the read-only Eidos context and blast-radius HTTP index service (`:8081`). |
| `serve-worker ... [--runner local-docker\|k8s] [--artifact-backend postgres\|filesystem] [--holdout-dir PATH] [--holdout-command CMD] [--holdout-timeout N] [--index-service-url URL] [--api-token-env ENV] [--dry-run]` | Run Temporal control-plane and per-provider workers configured from PostgreSQL 18 (waits gracefully when `setup_completed=false`). |
| `metrics --input PATH [--json]` | Evaluate Phase 4 readiness metrics and concurrency ramp decisions (`5 -> 25 -> 100 -> 500 -> 1,000`). |

## Intake HTTP API (`serve-intake`)

| Endpoint | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /healthz` | None | Liveness, `db_ok`, `setup_completed`, and dynamically resolved forge status (`github_enabled`, `gitlab_enabled`). |
| `POST /v1/tickets` | Bearer (`FACTORY_API_TOKEN`) | Submit a size-bounded ticket workflow (optional `provider`/`model` auto-resolved from `allocation_rules`, `domain_tag`, `labels`, `agent_overrides`; `503` while `setup_completed=false` or breaker open). |
| `POST /webhooks/github` | `X-Hub-Signature-256` | Dynamically resolve enabled GitHub repo credentials from PostgreSQL; handle Option 1 approvals and PR-closed/merged lock release. |
| `POST /webhooks/gitlab` | `X-Gitlab-Token` | Dynamically resolve enabled GitLab repo credentials from PostgreSQL; handle Option 1 approvals and MR close/merge lock release. |

## Console Ops HTTP API (`serve-console-api`)

All `/v1/*` routes fail closed with HTTP `401` unless authenticated via `Authorization: Bearer $FACTORY_API_TOKEN` (`X-Factory-Actor` records the operator identity in `audit_events`):

- **Setup & Configuration**: `GET /v1/setup/status`, `POST /v1/setup/complete`, `GET/PUT /v1/settings`, `GET /v1/secrets/allowed`, `GET/POST/PUT/DELETE /v1/repos`, `GET/POST/PUT/DELETE /v1/providers`, `GET/PUT /v1/harnesses`.
- **Agents, HTTP MCPs & Allocations**: `GET/POST/PUT/DELETE /v1/mcps`, `GET /v1/mcps/{id}/revisions`, `POST /v1/mcps/{id}/rollback`, `GET/POST/PUT/DELETE /v1/agents`, `GET /v1/agents/{id}/revisions`, `POST /v1/agents/{id}/rollback`, `GET /v1/agents/utilization`, `GET/POST/PUT/DELETE /v1/allocations`, `POST /v1/allocations/preview`.
- **Read, SSE & Lifecycle**: `GET /v1/overview`, `GET /v1/config`, `GET /v1/metrics/readiness`, `GET/POST /v1/tickets`, `GET /v1/tickets/{ticket_id}`, `POST /v1/tickets/{ticket_id}/{approve-spec,cancel,retry,release-locks,flags}`, `GET /v1/locks`, `GET /v1/waves`, `POST /v1/waves/run`, `POST /v1/blast-radius`, `GET /v1/circuit-breaker`, `POST /v1/circuit-breaker/{trip,reset}`, `POST /v1/maintenance/archive`, `GET /v1/audit-events`, `GET /v1/events/stream`.

## Development Quickstart

```bash
uv sync
uv run eidos-factory info
uv run eidos-factory spec-hash eidos/deltas/dlt-2026-002-add-temporal-9ee1.md

# Lint, format, typecheck, and test
uv run ruff check packages apps tests
uv run ruff format --check packages apps tests
uv run ty check
uv run pytest --cov --cov-report=term-missing
```
