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
Executes strictly read-only `eidos context --json` (single `-c` component ID) and `eidos index blast-radius --json` subprocesses (`shell=False`, minimal allowlisted env stripping `FACTORY_API_TOKEN` and all secrets) via native `asyncio.create_subprocess_exec` bounded by `asyncio.Semaphore(max_concurrent_queries)` (killing child processes on timeout or cancellation), with flag, glob (`*`, `?`, `[`, `]`), comma/brace CSV, path-traversal, and symlink-escape guards, bounded JSON body handling (`413`), generic `502`/`504` error responses without leaking `stderr`, and Bearer-authenticated ASGI endpoints (`/healthz`, `/v1/context`, `/v1/blast-radius`).

## Public Surface
- `ContextTier`
- `BlastConfidence`
- `IndexServiceError`
- `ReadOnlyIndexService`
- `build_index_http_app`
