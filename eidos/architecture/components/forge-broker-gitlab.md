---
type: tech/component
id: CMP-FORGE-BROKER-GITLAB
title: "GitLab REST v4 Forge Broker"
container: CNT-FACTORY-FORGE-BROKER
status: active
source_path: "src/eidos_factory/forge_broker/gitlab.py"
domain: DOM-ORCHESTRATION
---
# Component: GitLab REST v4 Forge Broker

## Responsibility
Implements `ForgeBroker` over GitLab REST API v4 for GitLab.com and self-hosted CE/EE, supporting Draft MR creation/promotion, atomic `/repository/commits` writes, constant-time `X-Gitlab-Token` webhook verification with open-MR / non-bot / anti-self-approval / `allowed_approvers` / unquoted-command authorization, live MR head SHA lookup (`get_pr_head_sha`), commit status checks, and SHA-guarded merges.

## Public Surface
- `DEFAULT_GITLAB_API_URL`
- `GitLabForgeBroker`
