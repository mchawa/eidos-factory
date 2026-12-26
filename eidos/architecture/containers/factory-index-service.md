---
type: tech/container
id: CNT-FACTORY-INDEX-SERVICE
title: "Read-Only Eidos Context & Blast-Radius Index Service"
status: active
container_type: service
runtime: "Python 3.14 / Starlette / Eidos CLI"
source_path: "apps/index-service/src/index_service"
domain: DOM-ORCHESTRATION
tier: service

contracts:
  provides: []
  consumes: []
---
# Container: Read-Only Eidos Context & Blast-Radius Index Service

## Architectural Boundary
Service-tier read-only HTTP wrapper executing sanitized `eidos context --json` and `eidos index blast-radius --json` async subprocesses (`shell=False`, minimal allowlisted env stripping ambient secrets, bounded by `asyncio.Semaphore`, rejecting flag/glob/comma/brace/path/symlink injection) against a mounted target repository checkout (writable for `eidos/.cache/index.db` WAL mode).

## Public Surface
- `DEFAULT_MAX_INDEX_BODY_BYTES`
- `ReadOnlyIndexService`
- `IndexServiceError`
- `build_index_http_app`
- `ContextTier`
- `BlastConfidence`
