---
type: tech/container
id: CNT-FACTORY-FORGE-BROKER
title: "GitHub & GitLab Forge Broker"
status: active
container_type: library
runtime: "Python 3.14 / httpx"
source_path: "packages/factory-core/src/factory_core/forge_broker"
domain: DOM-ORCHESTRATION
tier: extensibility

contracts:
  provides: []
  consumes: []
---
# Container: GitHub & GitLab Forge Broker

## Architectural Boundary
Isolated broker layer holding forge credentials outside agent sandboxes. Implements pooled `httpx.AsyncClient` connections with retry/backoff, Option 1 Draft PR/MR creation (and Direct Mode ready PR/MR creation), authenticated approval, PR-closed/merged, and branch-push (`PushEvent`) webhook parsing, SHA-guarded Stage-2 commits (including per-file `last_commit_id` and executable `chmod` on GitLab), ready-for-review transitions, commit status reporting, and SHA-guarded merges for both GitHub and GitLab.

## Public Surface
- `ForgeBroker`
- `GitHubForgeBroker`
- `GitLabForgeBroker`
- `ForgeBrokerError`
- `ForgeConfigurationError`
- `ForgeWebhookAuthError`
- `DraftSpecPRRequest`
- `CodePushRequest`
- `CommitStatusReport`
- `ApprovalEvidence`
- `PRClosedEvent`
- `PullRequestRef`
- `PushEvent`
- `has_unquoted_command_line`
- `is_retryable_response`
- `parse_retry_after_seconds`
- `request_with_retry`
