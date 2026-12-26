---
type: tech/component
id: CMP-INDEX-SERVICE-CLIENT
title: "Read-Only Eidos CLI Index Service"
container: CNT-FACTORY-INDEX-SERVICE
status: active
source_path:
  - "apps/index-service/src/index_service/api/app.py"
  - "apps/index-service/src/index_service/services/service.py"
domain: DOM-ORCHESTRATION
---
# Component: Read-Only Eidos CLI Index Service

## Responsibility
Implements `ReadOnlyIndexService` (`services/service.py`) and `build_index_http_app` (`api/app.py`) serving `CTR-FACTORY-INDEX-API`. Routes `/v1/context` and `/v1/blast-radius` against either a static single-repo checkout or multi-repo bounded LRU `(repo_id, sha)` worktree checkouts managed by `CMP-INDEX-SNAPSHOT-BUILDER` via strictly read-only `eidos context --json` (single `-c` component ID) and `eidos index blast-radius --json` async subprocesses (`shell=False`, minimal allowlisted env stripping `FACTORY_API_TOKEN`, `INDEX_READ_TOKEN`, and all secrets, bounded by `asyncio.Semaphore(max_concurrent_queries)`, with flag, glob, comma/brace CSV, path-traversal, and symlink-escape guards, bounded `256 KiB` JSON bodies returning `413`, and generic `502`/`504` responses without leaking `stderr`). Enforces split Bearer authentication accepting read-only `INDEX_READ_TOKEN` or `FACTORY_API_TOKEN` on `GET /v1/repos`, `GET /v1/repos/{repo_id}/index-snapshot`, `POST /v1/embed`, `POST /v1/context`, and `POST /v1/blast-radius` while rejecting `INDEX_READ_TOKEN` with HTTP `403` on `POST /v1/repos/{repo_id}/index-snapshot/rebuild`, `GET /v1/admin/config`, and `PUT /v1/admin/config` (unauthenticated requests fail closed with `401`). Exposes unauthenticated `GET /healthz` and direct `POST /webhooks/github` and `POST /webhooks/gitlab` push webhook routes reusing `ForgeBroker.verify_and_parse_push` against per-repo `webhook_secret_env` credentials.

## Public Surface
- `BlastConfidence`
- `ContextTier`
- `DEFAULT_MAX_INDEX_BODY_BYTES`
- `IndexServiceError`
- `ReadOnlyIndexService`
- `build_index_http_app`
