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
Defines the `ForgeBroker` protocol (with covariant read-only `forge` property), strict Pydantic request/response models, safe repo-relative path normalization, URL encoding for nested GitLab groups, env-only secret resolution, and secret redaction helpers.

## Public Surface
- `ForgeBroker`
- `ForgeBrokerError`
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
- `encode_project_path`
- `parse_webhook_json`
