# CLI & API Reference

!!! note "Canonical contracts live in `eidos/`"
    This page provides a quick index only. For authoritative flags, exit codes, status codes, and schemas, consult the living contracts and OpenAPI files:

    - CLI contract: [`CTR-FACTORY-CLI`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-cli.md)
    - Index Service HTTP API contract: [`CTR-FACTORY-INDEX-API`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-index-api.md)
    - Intake HTTP API contract: [`CTR-FACTORY-INTAKE-API`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-intake-api.md)
    - Console Ops HTTP API contract: [`CTR-FACTORY-CONSOLE-API`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-console-api.md)
    - OpenAPI 3.1.0 specs: [`index_service/api/openapi.yaml`](https://github.com/mchawa/eidos-factory/blob/main/apps/index-service/src/index_service/api/openapi.yaml), [`intake/api/openapi.yaml`](https://github.com/mchawa/eidos-factory/blob/main/apps/intake/src/intake/api/openapi.yaml), [`console_api/api/openapi.yaml`](https://github.com/mchawa/eidos-factory/blob/main/apps/console-api/src/console_api/api/openapi.yaml)

## CLI Commands (`eidos-factory`)

| Command | Summary |
| :--- | :--- |
| `--version` | Display the installed `eidos-factory` version. |
| `info [--json]` | Show control-plane metadata (`config_backend: "postgresql"`, version, default harness, spec approval mode). |
| `spec-hash <DELTA_PATH> [--verify HASH]` | Compute or verify the canonical SHA-256 Option 1 contract hash (`mutations` + `expect`). |
| `db-upgrade [--revision REV] [--sql]` | Apply Alembic PostgreSQL migrations and idempotently seed first-boot defaults (or emit offline DDL with `--sql`). |
| `serve-intake ... [--index-service-url URL]` | Run the DB-driven Starlette ticket API and GitHub/GitLab webhook HTTP server (`:8080`, returns `503` while `setup_completed=false`; dispatches default-branch push snapshot rebuilds fail-open). |
| `serve-console-api ... [--mode full\|index-only] [--index-service-url URL]` | Run the dedicated Control-Plane Operator Console Ops API (`:8082`) with Setup Wizard, CRUD, `/v1/remote-index/*` sync & rebuilds, revision history/rollback, allocation simulator, SSE, and audited controls (`--mode index-only` runs without Temporal). |
| `serve-index ... [--repo PATH] [--repos-config FILE] [--snapshot-dir DIR] [--model-dir DIR] [--enable-embeddings] [--history-depth N] [--max-snapshots N] [--poll-interval-seconds N] [--api-token-env ENV] [--read-token-env ENV]` | Run the DB-free multi-repo Eidos index snapshot server, warm Harrier ONNX embedding server, direct push webhook receiver, and context/blast-radius HTTP service (`:8081`). |
| `build-index-snapshot --repo PATH\|--repo-clone-url URL [--repo-id N] [--repo-slug SLUG] [--snapshot-dir DIR] [--enable-embeddings] [--json]` | Build and publish one verified compressed Eidos SQLite index snapshot from CLI or CI. |
| `serve-worker ... [--runner local-docker\|k8s] [--artifact-backend postgres\|filesystem] [--holdout-dir PATH] [--holdout-command CMD] [--holdout-timeout N] [--index-service-url URL] [--api-token-env ENV] [--index-read-token-env ENV] [--k8s-index-read-secret SECRET] [--dry-run]` | Run Temporal control-plane and per-provider workers configured from PostgreSQL 18 (waits gracefully when `setup_completed=false`). |
| `metrics --input PATH [--json]` | Evaluate Phase 4 readiness metrics and concurrency ramp decisions (`5 -> 25 -> 100 -> 500 -> 1,000`). |

## Index Service HTTP API (`serve-index`, `:8081`)

`index-service` enforces split Bearer authentication (`DEC-INDEX-SPLIT-READ-TOKEN`): `INDEX_READ_TOKEN` grants read/snapshot/embed access and receives HTTP `403` on `/rebuild` and `/v1/admin/config`, whereas `FACTORY_API_TOKEN` grants all API routes.

| Endpoint | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /healthz` | None | Liveness, configured `repo_count`, and embedding readiness (`embeddings_enabled`, `embeddings_ready`). |
| `GET /v1/repos` | Read or Admin Bearer | List configured repositories and latest snapshot metadata (used by `eidos index pull` to auto-resolve `repo_id`). |
| `GET /v1/repos/{repo_id}/index-snapshot` | Read or Admin Bearer | Stream read-only compressed SQLite snapshot (`?sha=latest\|<sha>&encoding=zstd\|gzip`, `If-None-Match` -> `304`, `X-Eidos-Snapshot-Sha256` & `X-Eidos-Snapshot-Wire-Sha256` headers). |
| `POST /v1/repos/{repo_id}/index-snapshot/rebuild` | Admin Bearer only | Trigger an idempotent bounded-queue snapshot rebuild (`202` queued/running, `200` when `wait=true`, `403` for `INDEX_READ_TOKEN`). |
| `POST /v1/embed` | Read or Admin Bearer | Compute Harrier ONNX embeddings via isolated `/opt/eidos` stdio worker (`is_query`, max 16 texts / 16,384 chars / 256 KiB; `503` when disabled or weights unavailable). |
| `GET` / `PUT /v1/admin/config` | Admin Bearer only | Inspect or atomically push sanitized multi-repo config (env-var refs only; persisted to `<snapshot_dir>/admin_config.json`, `403` for `INDEX_READ_TOKEN`). |
| `POST /webhooks/github`, `POST /webhooks/gitlab` | `X-Hub-Signature-256` / `X-Gitlab-Token` | Direct default-branch push webhook triggers for standalone Remote Index Only deployments (`Push Hook` on GitLab; ignores tags and branch deletions). |
| `POST /v1/context`, `POST /v1/blast-radius` | Read or Admin Bearer | Execute read-only `eidos context --json` and `eidos index blast-radius --json` against bounded LRU `(repo_id, sha)` worktrees. |

## Intake HTTP API (`serve-intake`)

| Endpoint | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /healthz` | None | Liveness, `db_ok`, `setup_completed`, and dynamically resolved forge status (`github_enabled`, `gitlab_enabled`). |
| `POST /v1/tickets` | Bearer (`FACTORY_API_TOKEN`) | Submit a size-bounded ticket workflow (optional `provider`/`model` auto-resolved from `allocation_rules`, `domain_tag`, `labels`, `agent_overrides`; `503` while `setup_completed=false` or breaker open). |
| `POST /webhooks/github` | `X-Hub-Signature-256` | Dynamically resolve enabled GitHub repo credentials from PostgreSQL; handle Option 1 approvals, PR-closed/merged lock release, and default-branch `push` snapshot rebuild dispatch. |
| `POST /webhooks/gitlab` | `X-Gitlab-Token` | Dynamically resolve enabled GitLab repo credentials from PostgreSQL; handle Option 1 approvals, MR close/merge lock release, and default-branch `Push Hook` snapshot rebuild dispatch. |

## Console Ops HTTP API (`serve-console-api`)

All `/v1/*` routes fail closed with HTTP `401` unless authenticated via `Authorization: Bearer $FACTORY_API_TOKEN` (`X-Factory-Actor` records the operator identity in `audit_events`):

- **Setup & Configuration**: `GET /v1/setup/status`, `POST /v1/setup/complete` (supports `deployment_mode: "full" | "index_only"`), `GET/PUT /v1/settings`, `GET /v1/secrets/allowed`, `GET/POST/PUT/DELETE /v1/repos` (with per-repo `index_enabled`, `index_history_depth`, `index_max_snapshots` + automatic `PUT /v1/admin/config` sync), `GET/POST/PUT/DELETE /v1/providers`, `GET/PUT /v1/harnesses`.
- **Remote Index Management**: `GET /v1/remote-index`, `PUT /v1/remote-index/settings`, `POST /v1/remote-index/sync`, `POST /v1/remote-index/repos/{repo_id}/rebuild` (all mutations audited and broadcast via `remote_index_updated` SSE).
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
