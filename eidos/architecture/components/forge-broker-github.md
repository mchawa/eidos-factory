---
type: tech/component
id: CMP-FORGE-BROKER-GITHUB
title: "GitHub REST Forge Broker"
container: CNT-FACTORY-FORGE-BROKER
status: active
source_path: "packages/factory-core/src/factory_core/forge_broker/github.py"
domain: DOM-ORCHESTRATION
---
# Component: GitHub REST Forge Broker

## Responsibility
Implements `ForgeBroker` over GitHub REST API v3 using a pooled loop-aware `httpx.AsyncClient` (`aclose()` / async context manager) with bounded retries on `429`/rate-limit `403`/`5xx`/transport errors, idempotent `open_draft_pr` branch/PR recovery, Git Data API atomic commits preserving executable bit `100755`, GraphQL `markPullRequestReadyForReview`, constant-time `X-Hub-Signature-256` webhook verification for approvals (`author_association` / `allowed_approvers` / open-PR / non-bot / unquoted-command), PR-closed/merged events (`verify_and_parse_pr_closed`), and branch push events (`verify_and_parse_push` matching `X-GitHub-Event: push` on `refs/heads/*`, ignoring `refs/tags/*` and all-zero branch-deletion SHAs while extracting commit SHA, branch, and repository `full_name`), live PR head SHA lookup (`get_pr_head_sha`), commit status checks, and SHA-guarded merges without embedding tokens in URLs or shell commands.

## Public Surface
- `DEFAULT_GITHUB_API_URL`
- `GitHubForgeBroker`
