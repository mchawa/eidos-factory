---
type: product/persona
id: PER-DEVELOPER-CLIENT
title: "Developer & CI Eidos Client"
status: active
role_type: human_engineer
---
# Persona: Developer & CI Eidos Client

Developer workstation or CI runner executing the `eidos` CLI against repositories indexed by `eidos-factory`. Authenticates with a least-privilege repo-scoped read API token (`EIDOS_INDEX_REMOTE_TOKEN`), discovers authorized repositories via `GET /v1/repos`, downloads verified compressed SQLite snapshots via `GET /v1/repos/{repo_id}/index-snapshot` (with `ETag`/`304` conditional caching and optional `302` presigned S3 redirects), and requests warm Harrier ONNX query or bounded document embeddings via `POST /v1/embed`.
