---
type: tech/component
id: CMP-FORGE-BROKER-GITLAB
title: "GitLab REST v4 Forge Broker"
container: CNT-FACTORY-FORGE-BROKER
status: active
source_path: "packages/factory-core/src/factory_core/forge_broker/gitlab.py"
domain: DOM-ORCHESTRATION
---
# Component: GitLab REST v4 Forge Broker

## Responsibility
Implements `ForgeBroker` over GitLab REST API v4 for GitLab.com and self-hosted CE/EE using a pooled loop-aware `httpx.AsyncClient` (`aclose()` / async context manager) with bounded retries on `429`/`5xx`/transport errors, idempotent Draft/ready MR creation and promotion (stripping repeating `Draft:`/`[Draft]`/`(Draft)` prefixes and verifying `draft != true`), atomic `/repository/commits` writes resolving per-file `X-Gitlab-Last-Commit-Id` via `HEAD` for updates/deletes and emitting `chmod` actions for executable files, constant-time `X-Gitlab-Token` webhook verification for approvals (open-MR / non-bot / anti-self-approval / `allowed_approvers` / unquoted-command), MR-closed/merged events (`verify_and_parse_pr_closed`), and branch push events (`verify_and_parse_push` requiring `object_kind == 'push'` and `X-Gitlab-Event: Push Hook`, ignoring `refs/tags/*` and all-zero deletion SHAs while extracting `after`/`checkout_sha`, branch, and project `path_with_namespace`), live MR head SHA lookup (`get_pr_head_sha`), idempotent commit status checks, and SHA-guarded merges (with fast-forward `sha` fallback).

## Public Surface
- `DEFAULT_GITLAB_API_URL`
- `GitLabForgeBroker`
