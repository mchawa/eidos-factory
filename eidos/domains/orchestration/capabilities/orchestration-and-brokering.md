---
type: product/capability
id: CAP-ORCHESTRATION-AND-BROKERING
title: "Temporal Single-PR Orchestration & Forge Brokering"
domain: DOM-ORCHESTRATION
status: active
version: "0.1.0"

business:
  personas:
    - eidos/personas/factory-operator.md
    - eidos/personas/autonomous-worker.md
  policies:
    - eidos/policies/zero-llm-sdks.md

technical:
  containers:
    - "CNT-FACTORY-DB"
    - "CNT-FACTORY-GATEKEEPER"
    - "CNT-FACTORY-SCHEDULER"
    - "CNT-FACTORY-FORGE-BROKER"
    - "CNT-FACTORY-WORKFLOWS"
  components:
    - "CMP-DB-REPOSITORY"
    - "CMP-GATEKEEPER-SPEC-APPROVAL"
    - "CMP-SCHEDULER-LOCK-MANAGER"
    - "CMP-SCHEDULER-SPEC-ALLOCATOR"
    - "CMP-FORGE-BROKER-PROTOCOL"
    - "CMP-FORGE-BROKER-GITHUB"
    - "CMP-FORGE-BROKER-GITLAB"
    - "CMP-WORKFLOW-SINGLE-PR"
    - "CMP-WORKFLOW-ARCHIVE"
  contracts: []
  invariants:
    - id: INV-SPEC-ALLOC-UNIQUE
      rule: "Concurrent SpecIdAllocator calls for the same (repo_id, prefix, year) must never emit duplicate IDs and must isolate sequences per repo_id and prefix."
      test_binding: "packages/factory-core/tests/test_scheduler.py::test_spec_allocator_produces_unique_repo_scoped_ids"
    - id: INV-LOCK-DISJOINT-WRITE
      rule: "LockManager must serialize overlapping write locks (add/modify/remove/deprecate) on the same (repo_id, scope_key) while allowing concurrent read_guard locks and releasing locks deterministically."
      test_binding: "packages/factory-core/tests/test_scheduler.py::test_lock_manager_disjoint_writes_and_wave_selection"
    - id: INV-APPROVAL-HASH-FAIL-CLOSED
      rule: "evaluate_spec_approval must fail closed on missing delimiters, duplicate YAML keys, malformed hashes, or mutation/expect edits while permitting status and vcs updates."
      test_binding: "packages/factory-core/tests/test_spec_approval.py::test_spec_approval_allows_status_rebase_and_fails_closed"
    - id: INV-FORGE-WEBHOOK-AUTH
      rule: "Both GitHubForgeBroker and GitLabForgeBroker must reject webhook payloads with missing or invalid signatures/tokens using constant-time comparison."
      test_binding: "packages/factory-core/tests/test_forge_brokers.py::test_forge_webhook_auth_and_secret_redaction"
    - id: INV-FORGE-NO-SECRET-LEAK
      rule: "GitHubForgeBroker and GitLabForgeBroker must never embed credential values in URLs, __repr__ output, or raised error messages."
      test_binding: "packages/factory-core/tests/test_forge_brokers.py::test_forge_webhook_auth_and_secret_redaction"
    - id: INV-FORGE-MERGE-SHA-GUARD
      rule: "merge_pr must require a non-empty expected_sha and pass it to the forge merge API so moved PR/MR heads cannot be merged blindly."
      test_binding: "packages/factory-core/tests/test_forge_brokers.py::test_github_and_gitlab_single_pr_lifecycle_and_sha_guard"
    - id: INV-WORKFLOW-RELEASES-LOCKS
      rule: "SinglePRTicketWorkflow must release declared/held delta_locks in a finally block on failure, rejection, lock timeout, or cancellation, while retaining held locks when returning ready_for_merge until merge/close; exploration mode must never invoke publish_and_mark_ready."
      test_binding: "apps/worker/tests/test_workflows.py::test_planned_single_pr_workflow_and_lock_release_invariant"
---
# Capability: Temporal Single-PR Orchestration & Forge Brokering

## Job To Be Done (JTBD)
Run durable Option 1 Single-PR, Direct, and Exploration ticket workflows on Temporal over a single repository first (with `repo_id` preserved for future multi-repo scaling), using centralized spec IDs, blast-radius conflict locks, fail-closed approval hash gates, and scoped GitHub and GitLab forge brokers.
