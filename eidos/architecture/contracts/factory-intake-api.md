---
type: tech/contract
id: CTR-FACTORY-INTAKE-API
title: "Eidos Factory Intake HTTP API Contract"
status: active
version: "0.6.0"
container: CNT-FACTORY-INTAKE
specification_file: "apps/intake/src/intake/api/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory Intake HTTP API Contract

## Endpoints
- `GET /healthz` — liveness, database reachability (`db_ok`), `setup_completed`, and dynamically resolved forge status (`github_enabled`, `gitlab_enabled`).
- `POST /v1/tickets` — Bearer-authenticated (`FACTORY_API_TOKEN`) size-bounded (`413`) ticket workflow start returning `503` while `setup_completed=false` or when the shared circuit breaker is open. Resolves allowed providers dynamically from `provider_configs`; accepts optional `provider`/`model` (auto-resolved via `allocation_rules` when omitted, returning `400` if unmatched), optional `domain_tag`, `labels`, and `agent_overrides` (immutable stage-to-agent map). Persists `upsert_ticket` in PostgreSQL (`409` duplicate workflow or cross-repo collision) and returns `202`.
- `POST /webhooks/github` — `X-Hub-Signature-256` verified GitHub webhook (`X-GitHub-Event`) resolving enabled GitHub repository credentials and `spec_approval` settings dynamically from PostgreSQL. Handles Option 1 approval comments/labels, `pull_request` closed/merged lock release, and verified default-branch `push` events triggering idempotent fail-open `index-snapshot/rebuild` requests on `index-service` (`CTR-FACTORY-INDEX-API`, returning `202` when triggered or `200` when ignored or fail-open).
- `POST /webhooks/gitlab` — `X-Gitlab-Token` verified GitLab webhook (`X-Gitlab-Event`) resolving enabled GitLab repository credentials and `spec_approval` settings dynamically from PostgreSQL. Handles Option 1 approval notes/labels, merge-request close/merge lock release, and verified default-branch `Push Hook` events triggering idempotent fail-open `index-snapshot/rebuild` requests on `index-service` (`CTR-FACTORY-INDEX-API`, returning `202` when triggered or `200` when ignored or fail-open).
