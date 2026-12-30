---
type: design/flow
id: FLOW-TOKEN-PROVISIONING
title: "Scoped API Token Provisioning & Client Snapshot Pull Flow"
status: active
version: "1.0.0"
flow_type: client_internal
steps:
  - step: 1
    title: "Authenticate as Operator"
    screen: SCR-LOGIN
    client: CLT-FACTORY-CONSOLE
    action: "Sign in at /login with an admin API token."
    outcome: "Operator session established in HttpOnly SameSite=Strict cookie."
  - step: 2
    title: "Create Repo-Scoped API Token"
    screen: SCR-API-TOKENS
    client: CLT-FACTORY-CONSOLE
    action: "Open Create Token on /tokens, choose role=read, scope_mode=selected_repos (or all_repos), select authorized repos, and set optional rate_limit_rpm and expiration."
    outcome: "POST /v1/admin/tokens stores only the SHA-256 token_hash in PostgreSQL, records an audit event, and returns plaintext_token once."
  - step: 3
    title: "Reveal Once & Deliver to Client"
    screen: SCR-API-TOKENS
    client: CLT-FACTORY-CONSOLE
    action: "Copy plaintext_token from the reveal-once banner and export EIDOS_INDEX_REMOTE_TOKEN on developer/CI machines."
    outcome: "Developer client accesses authorized GET /v1/repos, GET /v1/repos/{repo_id}/index-snapshot, and POST /v1/embed while unauthorized repos return 403."
  - step: 4
    title: "Revoke Compromised or Expired Token"
    screen: SCR-API-TOKENS
    client: CLT-FACTORY-CONSOLE
    action: "Trigger confirmed Revoke on /tokens."
    outcome: "DELETE /v1/admin/tokens/{token_id} sets revoked_at and immediately rejects subsequent client requests with 401."
---
# Flow: Scoped API Token Provisioning & Client Snapshot Pull Flow

End-to-end operator workflow on `SCR-API-TOKENS` for provisioning least-privilege `selected_repos` or `all_repos` read tokens, delivering reveal-once credentials to developer clients, and revoking tokens immediately on rotation.
