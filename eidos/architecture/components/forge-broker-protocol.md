---
type: tech/component
id: CMP-FORGE-BROKER-PROTOCOL
title: "Forge Broker Protocol & Models"
container: CNT-FACTORY-FORGE-BROKER
status: active
source_path: "packages/factory-core/src/factory_core/forge_broker/base.py"
domain: DOM-ORCHESTRATION
---
# Component: Forge Broker Protocol & Models

## Responsibility
Defines the `ForgeBroker` protocol (with covariant read-only `forge` property, `verify_and_parse_pr_closed`, and `verify_and_parse_push` ignoring tag refs and all-zero branch-deletion SHAs), strict Pydantic request/response models (including `draft` flag on `DraftSpecPRRequest`, `PRClosedEvent`, `PushEvent`, `executable` mode on `FileChange`, and URL validation on `CommitStatusReport`), HTTP rate-limit/5xx/transport retry helpers (`parse_retry_after_seconds`, `is_retryable_response`, `request_with_retry`), canonical repo-relative path normalization rejecting empty/dot/traversal segments, URL encoding for nested GitLab groups, stripped env-only secret resolution (`ForgeConfigurationError`), multi-form secret redaction, and Markdown-fence-aware command matching (`has_unquoted_command_line`).

## Public Surface
- `ForgeBroker`
- `ForgeBrokerError`
- `ForgeConfigurationError`
- `ForgeWebhookAuthError`
- `FileChange`
- `PullRequestRef`
- `DraftSpecPRRequest`
- `CodePushRequest`
- `CommitStatusReport`
- `ApprovalEvidence`
- `PRClosedEvent`
- `PushEvent`
- `normalize_repo_file_path`
- `encode_ref_segment`
- `verify_matching_pr`
- `resolve_secret_env`
- `redact_secret`
- `parse_retry_after_seconds`
- `is_retryable_response`
- `request_with_retry`
- `has_unquoted_command_line`
- `encode_project_path`
- `parse_webhook_json`
