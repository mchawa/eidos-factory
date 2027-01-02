---
type: product/persona
id: PER-DEVELOPER-CLIENT
title: "Developer & CI Eidos Client"
status: active
role_type: human_engineer
---
# Persona: Developer & CI Eidos Client

Developer workstation or CI runner executing the `eidos` CLI against repositories indexed by `eidos-factory`. Authenticates with a least-privilege repo-scoped read API token (`EIDOS_INDEX_REMOTE_TOKEN`), discovers authorized repositories and per-branch snapshot metadata via `GET /v1/repos` and `GET /v1/repos/{repo_id}/snapshots`, downloads verified compressed SQLite snapshots for default or tracked branches via `GET /v1/repos/{repo_id}/index-snapshot` (with `ETag`/`304` conditional caching, private immutable caching with `Vary: Authorization`, optional `302` presigned S3 redirects, and `404` `available_snapshots` merge-base fallback), browses sandboxed per-branch/per-commit Eidos Portals directly or via short-lived signed capability tickets (`POST /v1/repos/{repo_id}/portal/ticket`), and requests warm query or bounded document embeddings via `POST /v1/embed`.
