---
type: tech/component
id: CMP-FORGE-BROKER-GITHUB
title: "GitHub REST Forge Broker"
container: CNT-FACTORY-FORGE-BROKER
status: active
source_path: "src/eidos_factory/forge_broker/github.py"
domain: DOM-ORCHESTRATION
---
# Component: GitHub REST Forge Broker

## Responsibility
Implements `ForgeBroker` over GitHub REST API v3 (Git Data API atomic commits preserving executable bit `100755`), GraphQL `markPullRequestReadyForReview`, constant-time `X-Hub-Signature-256` webhook verification with maintainer `author_association` / `allowed_approvers` / open-PR / non-bot / unquoted-command authorization, live PR head SHA lookup (`get_pr_head_sha`), commit status checks, and SHA-guarded merges without embedding tokens in URLs or shell commands.

## Public Surface
- `DEFAULT_GITHUB_API_URL`
- `GitHubForgeBroker`
