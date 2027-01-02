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
Service-owned GitHub (`X-Hub-Signature-256`) and GitLab (`X-Gitlab-Token`) push webhook verification, delivery deduplication, and payload parser inside `CNT-API-INDEX`. Validates signature/token auth headers (`validate_webhook_auth_headers`) and repo slugs (`validate_repo_slug`) before JSON parsing or PostgreSQL lookup to prevent pre-auth DB DoS and status oracles, authenticates deliveries in constant time, extracts and deduplicates `X-GitHub-Delivery` / `X-Gitlab-Event-UUID` post-auth via bounded TTL `WebhookDeliveryCache`, filters tags and branch deletions (returning `None`), validates branch names via `factory_core.security.validate_branch_name`, and produces typed `PushEvent` records for coalesced job enqueueing.

## Public Surface
- `DEFAULT_WEBHOOK_DEDUP_MAX_ENTRIES`
- `DEFAULT_WEBHOOK_DEDUP_TTL_SECONDS`
- `PushEvent`
- `ForgeWebhookError`
- `ForgeWebhookAuthError`
- `ForgeConfigurationError`
- `WebhookDeliveryCache`
- `extract_unverified_repo_slug`
- `extract_webhook_delivery_id`
- `validate_webhook_auth_headers`
- `verify_and_parse_github_push`
- `verify_and_parse_gitlab_push`
