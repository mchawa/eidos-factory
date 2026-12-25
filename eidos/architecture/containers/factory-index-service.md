---
type: tech/container
id: CNT-FACTORY-INDEX-SERVICE
title: "Read-Only Eidos Context & Blast-Radius Index Service"
status: active
container_type: service
runtime: "Python 3.11+ / Starlette / Eidos CLI"
source_path: "src/eidos_factory/index_service"
domain: DOM-ORCHESTRATION
tier: service

contracts:
  provides: []
  consumes: []
---
# Container: Read-Only Eidos Context & Blast-Radius Index Service

## Architectural Boundary
Service-tier read-only HTTP wrapper executing sanitized `eidos context --json` and `eidos index blast-radius --json` subprocesses (`shell=False`, no flag/comma/brace/path/symlink injection) against a mounted target repository checkout (writable for `eidos/.cache/index.db` WAL mode).

## Public Surface
- `ReadOnlyIndexService`
- `IndexServiceError`
- `build_index_http_app`
- `ContextTier`
- `BlastConfidence`
