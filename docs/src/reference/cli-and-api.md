# CLI & Intake API

!!! note "Canonical contracts live in `eidos/`"
    This page provides a quick index only. For authoritative flags, exit codes, status codes, and schemas, consult the living contracts and OpenAPI file:

    - CLI contract: [`CTR-FACTORY-CLI`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-cli.md)
    - Intake HTTP API contract: [`CTR-FACTORY-INTAKE-API`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-intake-api.md)
    - Console Ops HTTP API contract: [`CTR-FACTORY-CONSOLE-API`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-console-api.md)
    - OpenAPI 3.1.0 specs: [`intake/api/openapi.yaml`](https://github.com/mchawa/eidos-factory/blob/main/apps/intake/src/intake/api/openapi.yaml), [`console_api/api/openapi.yaml`](https://github.com/mchawa/eidos-factory/blob/main/apps/console-api/src/console_api/api/openapi.yaml)

## CLI Commands (`eidos-factory`)

| Command | Summary |
| :--- | :--- |
| `--version` | Display the installed `eidos-factory` version. |
| `info [--json]` | Show control-plane metadata (name, version, schema version, default harness, spec approval mode). |
| `config validate [PATH] [--json]` | Validate `factory.yaml` against Open Factory Spec v0.1 + `x-eidos` rules. |
| `config show [PATH]` | Print canonical parsed JSON using Open Factory Spec field aliases. |
| `run ...` | Execute one task via `GooseAdapter` inside `LocalDockerRunner` (supports `--dry-run`, `--read-only`, `--mode cli\|acp`). |
| `spec-hash <DELTA_PATH> [--verify HASH]` | Compute or verify the canonical SHA-256 Option 1 contract hash (`mutations` + `expect`). |
| `register-repo [--config PATH] [--json]` | Idempotently register configured repositories into PostgreSQL `repos`. |
| `db-upgrade [--revision REV] [--sql]` | Apply Alembic PostgreSQL migrations (or emit offline DDL with `--sql`). |
| `serve-intake ...` | Run the Starlette ticket API and GitHub/GitLab webhook HTTP server (`:8080`, backed by `PostgresFactoryStateStore`). |
| `serve-console-api ...` | Run the dedicated Control-Plane Operator Console Ops API (`:8082`) with multi-replica PostgreSQL `LISTEN/NOTIFY` SSE, shared circuit breaker, and audited mutating controls. |
| `serve-index ...` | Run the read-only Eidos context and blast-radius HTTP index service (`:8081`). |
| `serve-worker ... [--runner local-docker\|k8s] [--artifact-backend postgres\|filesystem] [--holdout-dir PATH] [--holdout-command CMD] [--holdout-timeout N] [--index-service-url URL] [--api-token-env ENV] [--dry-run]` | Run Temporal control-plane (`SinglePRTicketWorkflow`, `DeltaArchiveWorkflow`, `WaveMergeWorkflow`) and per-provider workers backed by `FactoryStageExecutor` (`LocalDockerSandboxRunner` or `KubernetesStageSandboxRunner`; optional HTTP `index-service` blast-radius client; holdout fails closed under `--runner k8s`). |
| `metrics --input PATH [--json]` | Evaluate Phase 4 readiness metrics and concurrency ramp decisions (`5 -> 25 -> 100 -> 500 -> 1,000`). |

## Intake HTTP API (`serve-intake`)

| Endpoint | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /healthz` | None | Liveness and configured forge status (`github_enabled`, `gitlab_enabled`). |
| `POST /v1/tickets` | Bearer (`FACTORY_API_TOKEN`) | Submit a size-bounded `TicketRequest` workflow (`202` accepted, `409` duplicate, `413` too large, `503` orchestrator unavailable or shared circuit breaker open). |
| `POST /webhooks/github` | `X-Hub-Signature-256` | Deliver GitHub Option 1 approval signals (`pull_request` labeled, `issue_comment` `/approve-spec`, persisting approvals across initial and retried `-attempt-N` workflows) and release `delta_locks` on `pull_request` `closed`/merged events. |
| `POST /webhooks/gitlab` | `X-Gitlab-Token` | Deliver GitLab Option 1 approval signals (MR label or note `/approve-spec`, persisting approvals across initial and retried `-attempt-N` workflows) and release `delta_locks` on MR `close`/`merge` events. |

## Console Ops HTTP API (`serve-console-api`)

All `/v1/*` routes fail closed with HTTP `401` unless authenticated via `Authorization: Bearer $FACTORY_API_TOKEN` (`X-Factory-Actor` records the operator identity in `audit_events`):

- **Read & SSE**: `GET /v1/overview`, `GET /v1/config` (sanitized env-var names only), `GET /v1/metrics/readiness`, `GET /v1/tickets`, `GET /v1/tickets/{ticket_id}`, `GET /v1/locks`, `GET /v1/waves`, `POST /v1/blast-radius`, `GET /v1/circuit-breaker`, `GET /v1/audit-events`, `GET /v1/events/stream` (cross-replica PostgreSQL `LISTEN/NOTIFY`).
- **Audited Mutating Controls**: `POST /v1/tickets`, `POST /v1/tickets/{ticket_id}/approve-spec`, `POST /v1/tickets/{ticket_id}/cancel`, `POST /v1/tickets/{ticket_id}/retry`, `POST /v1/tickets/{ticket_id}/release-locks`, `POST /v1/tickets/{ticket_id}/flags`, `POST /v1/waves/run`, `POST /v1/circuit-breaker/trip`, `POST /v1/circuit-breaker/reset`, `POST /v1/maintenance/archive`.

## Development Quickstart

```bash
uv sync
uv run eidos-factory info
uv run eidos-factory config validate factory.yaml
uv run eidos-factory spec-hash eidos/deltas/dlt-2026-002-add-temporal-9ee1.md

# Lint, format, typecheck, and test
uv run ruff check packages apps tests
uv run ruff format --check packages apps tests
uv run ty check
uv run pytest --cov --cov-report=term-missing
```
