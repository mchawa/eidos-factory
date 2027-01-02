---
type: product/domain
id: DOM-REMOTE-INDEXING
title: "Multi-Repo Remote Indexing & Embedding Platform"
status: active
classification: core

owners:
  - "Eidos Factory Maintainers"
---
# Domain: Multi-Repo Remote Indexing & Embedding Platform

Core bounded context covering multi-repository Eidos SQLite `snapshots` construction, PostgreSQL 18 durable `index_jobs` queueing and commit coalescing, S3/RustFS immutable snapshot object storage, DB-managed SHA-256 repo-scoped `api_tokens`, authenticated GitHub and GitLab push webhook ingestion, DB-free warm embedding serving (`svc-embed`: default local Harrier ONNX pool or optional OpenAI-compatible HTTP upstream), and operator Web Console administration across 100+ repositories.
