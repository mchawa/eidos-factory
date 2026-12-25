---
type: tech/component
id: CMP-INDEX-SERVICE-CLIENT
title: "Read-Only Eidos CLI Index Service"
container: CNT-FACTORY-INDEX-SERVICE
status: active
source_path: "src/eidos_factory/index_service/service.py"
domain: DOM-ORCHESTRATION
---
# Component: Read-Only Eidos CLI Index Service

## Responsibility
Executes strictly read-only `eidos context --json` (single `-c` component ID) and `eidos index blast-radius --json` subprocesses (`shell=False`) in a worker thread with flag, comma/brace CSV, path-traversal, and symlink-escape guards, bounded JSON body handling (`413`), generic `502`/`504` error responses without leaking `stderr`, and Bearer-authenticated ASGI endpoints (`/healthz`, `/v1/context`, `/v1/blast-radius`).

## Public Surface
- `ContextTier`
- `BlastConfidence`
- `IndexServiceError`
- `ReadOnlyIndexService`
- `build_index_http_app`
