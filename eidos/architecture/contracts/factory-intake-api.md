---
type: tech/contract
id: CTR-FACTORY-INTAKE-API
title: "Eidos Factory Intake HTTP API Contract"
status: active
version: "0.4.0"
container: CNT-FACTORY-INTAKE
specification_file: "apps/intake/src/eidos_factory/intake/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory Intake HTTP API Contract

## Endpoints
- `GET /healthz` — liveness and configured forge status (`github_enabled`, `gitlab_enabled`).
- `POST /v1/tickets` — Bearer-authenticated (`FACTORY_API_TOKEN`) size-bounded (`413`) ticket workflow start persisted in PostgreSQL (`upsert_ticket`, rejecting cross-repo `ticket_id` collision with `409`) returning `202` (`409` duplicate workflow, `503` orchestrator unavailable or shared circuit breaker open).
- `POST /webhooks/github` — `X-Hub-Signature-256` verified GitHub webhook handling Option 1 approval comments/labels (`issue_comment`, `pull_request` `labeled`, persisting approval state and audit logs for both initial and `-attempt-N` retried workflow IDs) and `pull_request` closed/merged events that release `delta_locks` (size-bounded `413`; `503` if webhook secret unset or orchestrator unavailable).
- `POST /webhooks/gitlab` — `X-Gitlab-Token` verified GitLab webhook handling Option 1 approval notes/labels (`Note Hook`, `Merge Request Hook` label updates, persisting approval state and audit logs for both initial and `-attempt-N` retried workflow IDs) and merge-request `close`/`merge` events that release `delta_locks` (size-bounded `413`; `503` if webhook secret unset or orchestrator unavailable).
