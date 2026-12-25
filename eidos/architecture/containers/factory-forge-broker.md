---
type: tech/container
id: CNT-FACTORY-FORGE-BROKER
title: "GitHub & GitLab Forge Broker"
status: active
container_type: library
runtime: "Python 3.14 / httpx"
source_path: "src/eidos_factory/forge_broker"
domain: DOM-ORCHESTRATION
tier: extensibility

contracts:
  provides: []
  consumes: []
---
# Container: GitHub & GitLab Forge Broker

## Architectural Boundary
Isolated broker layer holding forge credentials outside agent sandboxes. Implements Option 1 Draft PR/MR creation, authenticated webhook approval parsing, SHA-guarded Stage-2 commits, ready-for-review transitions, commit status reporting, and SHA-guarded merges for both GitHub and GitLab.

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
- `PullRequestRef`
- `has_unquoted_command_line`
