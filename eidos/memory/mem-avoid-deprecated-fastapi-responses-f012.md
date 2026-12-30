---
type: agent/memory
id: MEM-AVOID-DEPRECATED-FASTAPI-RESPONSES-F012
title: Avoid deprecated fastapi.responses.ORJSONResponse under ty strict
category: feedback
status: active
summary: "FastAPI 0.170+ marks ORJSONResponse @deprecated, which fails ty (error-on-warning = true); use Pydantic v2 response_model serialization or an orjson.dumps Response subclass instead."
targets:
  entities:
    - CMP-API-INDEX-APP
    - CMP-INDEXER-DAEMON
    - CMP-SVC-EMBED-APP
  paths:
    - apps/api-index/src/api_index/api/app.py
    - apps/svc-embed/src/svc_embed/api/app.py
    - apps/worker-indexer/src/worker_indexer/api/health.py
verified_at: "2026-12-30"
verified_commit: 64ab986b7f3002846aed119d847e6a53d7301ccb
---
# Memory: Avoid deprecated fastapi.responses.ORJSONResponse under ty strict

## Guidance

In FastAPI >=0.170.6, importing or instantiating fastapi.responses.ORJSONResponse emits a deprecation warning that fails ty check because pyproject.toml sets error-on-warning = true. Return Pydantic v2 models directly with response_model (using FastAPI's native Rust JSON serializer) or subclass fastapi.Response / JSONResponse overriding render() with orjson.dumps(content).

## Why

Hit across api-index, svc-embed, and worker-indexer during FastAPI + Pydantic v2 migration (DLT-2026-023).
