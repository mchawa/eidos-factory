---
type: design/flow
id: FLOW-REPO-ONBOARDING-INDEX
title: "Repository Onboarding, Bulk Import & Snapshot Indexing Flow"
status: active
version: "1.0.0"
flow_type: client_internal
steps:
  - step: 1
    title: "Authenticate as Operator"
    screen: SCR-LOGIN
    client: CLT-FACTORY-CONSOLE
    action: "Submit bootstrap or DB admin token at /login."
    outcome: "Server validates token via GET /v1/admin/overview and sets AEAD-encrypted HttpOnly SameSite=Strict cookie."
  - step: 2
    title: "Register or Bulk Import Repositories"
    screen: SCR-REMOTE-INDEX
    client: CLT-FACTORY-CONSOLE
    action: "Add a repository or paste a JSON/YAML manifest of up to 500 repos in Bulk Import (optionally checking trigger_rebuild)."
    outcome: "api-index validates HTTPS clone URLs and secret env-var refs, upserts repos in PostgreSQL, logs audit_events, and coalesces initial index_jobs."
  - step: 3
    title: "Monitor Indexing Job Completion"
    screen: SCR-JOBS-QUEUE
    client: CLT-FACTORY-CONSOLE
    action: "Inspect queued/running jobs on /jobs and retry failed jobs if needed."
    outcome: "worker-indexer builds verified .zst/.gz SQLite snapshots, uploads to RustFS/S3, and commits snapshots atomically."
  - step: 4
    title: "Configure Developer Eidos Client"
    screen: SCR-REMOTE-INDEX
    client: CLT-FACTORY-CONSOLE
    action: "Copy the generated eidos/eidos.yaml snippet and webhook URL from /."
    outcome: "Developers configure context.index.remote_url and pull immutable snapshots with scoped read tokens."
---
# Flow: Repository Onboarding, Bulk Import & Snapshot Indexing Flow

End-to-end operator journey across `SCR-LOGIN`, `SCR-REMOTE-INDEX`, and `SCR-JOBS-QUEUE` to onboard 1 to 500 repositories and verify their first immutable snapshots.
