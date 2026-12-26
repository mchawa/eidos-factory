# `intake` Reference

## Package layout

| Path | Responsibility |
| --- | --- |
| `src/intake/api/app.py` | Starlette routes (`/healthz`, `/v1/tickets`, `/webhooks/github`, `/webhooks/gitlab`), bearer auth, payload validation |
| `src/intake/api/openapi.yaml` | OpenAPI contract |
| `src/intake/services/dispatcher.py` | `StoreApprovalResolver`, `TemporalTicketDispatcher`, dispatch errors, and circuit-breaker gating |
| `src/intake/__main__.py` | `python -m intake` CLI entrypoint |
| `tests/` | Localized unit tests (`test_intake.py`) |

## HTTP endpoints

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/healthz` | None | Liveness probe and forge enablement status |
| `POST` | `/v1/tickets` | Bearer | Validate ticket payload, check circuit breaker, start Temporal workflow |
| `POST` | `/webhooks/github` | HMAC-SHA256 | Parse approval or PR-closed webhook events |
| `POST` | `/webhooks/gitlab` | Secret token | Parse approval or MR-closed webhook events |

## Environment variables

- `DATABASE_URL` — PostgreSQL 18 DSN.
- `TEMPORAL_ADDRESS` / `TEMPORAL_NAMESPACE` — Temporal endpoint and namespace.
- `FACTORY_API_TOKEN` — required Bearer token (fail-closed when unset/empty).
- `GITHUB_WEBHOOK_SECRET` / `GITLAB_WEBHOOK_TOKEN` — optional forge webhook verification secrets.
