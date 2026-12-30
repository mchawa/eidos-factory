---
type: tech/component
id: CMP-API-INDEX-WEBHOOKS
title: "api-index GitHub & GitLab Push Webhook Verifier"
container: CNT-API-INDEX
status: active
source_path: "apps/api-index/src/api_index/services/webhooks.py"
domain: DOM-REMOTE-INDEXING
---
# Component: api-index GitHub & GitLab Push Webhook Verifier

## Responsibility
Service-owned GitHub (`X-Hub-Signature-256`) and GitLab (`X-Gitlab-Token`) push webhook verification and payload parser inside `CNT-API-INDEX`. Authenticates deliveries in constant time, filters tags and branch deletions (returning `None`), validates branch names via `factory_core.security.validate_branch_name`, and produces typed `PushEvent` records for coalesced job enqueueing.

## Public Surface
- `PushEvent`
- `ForgeWebhookError`
- `ForgeWebhookAuthError`
- `ForgeConfigurationError`
- `extract_unverified_repo_slug`
- `verify_and_parse_github_push`
- `verify_and_parse_gitlab_push`
