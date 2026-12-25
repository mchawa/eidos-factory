---
type: tech/component
id: CMP-FORGE-BROKER-PROTOCOL
title: "Forge Broker Protocol & Models"
container: CNT-FACTORY-FORGE-BROKER
status: active
source_path: "src/eidos_factory/forge_broker/base.py"
domain: DOM-ORCHESTRATION
---
# Component: Forge Broker Protocol & Models

## Responsibility
Defines the `ForgeBroker` protocol (with covariant read-only `forge` property), strict Pydantic request/response models (including `executable` mode on `FileChange` and URL validation on `CommitStatusReport`), canonical repo-relative path normalization rejecting empty/dot/traversal segments, URL encoding for nested GitLab groups, stripped env-only secret resolution (`ForgeConfigurationError`), multi-form secret redaction, and Markdown-fence-aware command matching (`has_unquoted_command_line`).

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
- `normalize_repo_file_path`
- `encode_ref_segment`
- `verify_matching_pr`
- `resolve_secret_env`
- `redact_secret`
- `has_unquoted_command_line`
- `encode_project_path`
- `parse_webhook_json`
