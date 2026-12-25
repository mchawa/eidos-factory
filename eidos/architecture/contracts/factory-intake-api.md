---
type: tech/contract
id: CTR-FACTORY-INTAKE-API
title: "Eidos Factory Intake HTTP API Contract"
status: active
version: "0.2.0"
container: CNT-FACTORY-INTAKE
specification_file: "src/eidos_factory/intake/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory Intake HTTP API Contract

## Endpoints
- `GET /healthz` — liveness and configured forge status (`github_enabled`, `gitlab_enabled`).
- `POST /v1/tickets` — Bearer-authenticated (`FACTORY_API_TOKEN`) size-bounded (`413`) ticket workflow start returning `202` (`409` duplicate workflow, `503` orchestrator unavailable).
- `POST /webhooks/github` — `X-Hub-Signature-256` verified GitHub Option 1 approval webhook (size-bounded `413`; `503` if webhook secret unset or orchestrator unavailable).
- `POST /webhooks/gitlab` — `X-Gitlab-Token` verified GitLab Option 1 approval webhook (size-bounded `413`; `503` if webhook secret unset or orchestrator unavailable).
