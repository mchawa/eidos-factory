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

Core bounded context covering multi-repository, multi-branch (`tracked_branches` globs) Eidos SQLite `snapshots` construction and optional static Eidos Portal bundle publishing, PostgreSQL 18 durable `index_jobs` queueing and per-branch commit coalescing, S3/RustFS immutable content-addressed snapshot and portal object storage, reusable PAT and GitHub App Forge credential profiles (`forge_credentials`), leader-elected GitHub Org / GitLab Group auto-discovery (`discovery_sources`), DB-managed SHA-256 repo-scoped `api_tokens`, authenticated GitHub and GitLab push webhook ingestion, sandboxed cookie-free portal ticket serving, DB-free warm embedding serving (`svc-embed`: default local Harrier ONNX pool or optional OpenAI-compatible HTTP upstream), and operator Web Console administration across 100+ repositories.
