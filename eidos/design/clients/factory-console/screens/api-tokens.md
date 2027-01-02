---
type: design/screen
id: SCR-API-TOKENS
title: "Scoped API Token Manager"
status: active
version: "1.0.0"
route: "/tokens"
states:
  - name: active
    description: "Lists active and revoked DB-managed SHA-256 API tokens with prefix, role, scope_mode, repo count, rate limit, expiry, last_used_at, Create Token sheet, and confirmed Revoke actions."
  - name: reveal_once
    description: "Displays the newly created plaintext_token strictly once in a dismissible copy panel immediately after POST /v1/admin/tokens returns 201."
  - name: empty
    description: "Prompts operators to issue their first repo-scoped read or admin token."
---
# Screen: Scoped API Token Manager

Token lifecycle console (`/tokens`) backed by `GET /v1/admin/tokens`, `POST /v1/admin/tokens`, and `DELETE /v1/admin/tokens/{token_id}`.

## Core Capabilities
- **Role & Repo-Scoped Provisioning**: Creates `read` tokens scoped to `all_repos` or `selected_repos` (server-backed searchable, paginated multi-repo selector preserving selections across pages for 100+ repos) or `admin` tokens (locked to `all_repos`), with optional `rate_limit_rpm` and expiration timestamp, and supports pagination plus status filtering (`All Tokens` / `Active Only`) across tokens.
- **Reveal-Once Delivery & Revocation**: Displays a one-time reveal banner containing the generated `plaintext_token` (with explicit `Cache-Control: no-store`) and a copy button so developers can configure `EIDOS_INDEX_REMOTE_TOKEN`; hashes are never returned by the API. Supports per-row confirmed instant revocation with in-flight submission disabling.
