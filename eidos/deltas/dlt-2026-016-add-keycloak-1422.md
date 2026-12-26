---
type: delta/mutation
id: DLT-2026-016-ADD-KEYCLOAK-1422
title: "Add Keycloak OIDC Login and Role-Based Authorization Across Control Plane"
status: proposed
vcs:
  branch: main
  base_commit: "bb2e436a5041f070cebe3cfe754a20fabdd3aaa7"
intent:
  kind: feature
  motivation: "Replace shared-token console login and self-asserted X-Factory-Actor attribution with Keycloak OIDC authentication (Authorization Code + PKCE in apps/console, strict JWKS-verified JWT Bearer auth in Python services) and backend-enforced 4-role RBAC (viewer, operator, approver, admin) across both operational and PostgreSQL 18 runtime-config routes plus narrow service scopes (index:read, tickets:write), requiring zero local user database or password management."
mutations:
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Add Keycloak (OIDC / OAuth2 IdP) to c4_context.external_systems and register CNT-FACTORY-AUTH (tier: core) in the C4 Level 2 container table."
    expect:
      body:
        contains:
          - "CNT-FACTORY-AUTH"
          - "Keycloak"
  - operation: add
    target: CNT-FACTORY-AUTH
    details: "Add framework-agnostic core authorization container in packages/factory-core/src/factory_core/auth providing shared OIDC JWKS JWT verification and RBAC permission evaluation across console-api, intake, and index-service (zero LLM SDKs, zero starlette dependency, pyjwt[crypto] MIT); add 'auth' to CORE_NON_CLI_SUBPACKAGES in tests/test_no_cross_service_imports.py; record DEC-AUTH-KEYCLOAK-OIDC-NO-USER-DB, DEC-AUTH-FOUR-ROLES-PLUS-SCOPES, and DEC-AUTH-BREAK-GLASS-AND-S2S-SPLIT (with rejected_alternatives)."
    expect:
      frontmatter:
        container_type: "library"
        tier: "core"
        source_path: "packages/factory-core/src/factory_core/auth"
        decisions.id:
          - "DEC-AUTH-KEYCLOAK-OIDC-NO-USER-DB"
          - "DEC-AUTH-FOUR-ROLES-PLUS-SCOPES"
          - "DEC-AUTH-BREAK-GLASS-AND-S2S-SPLIT"
      body:
        contains:
          - "OidcJwtVerifier"
          - "AuthenticatedPrincipal"
          - "Permission"
          - "ROLE_PERMISSIONS"
          - "authorize_headers"
          - "AuthError"
  - operation: add
    target: CMP-AUTH-OIDC-RBAC
    details: "Add framework-agnostic OIDC JWT verifier and RBAC component across packages/factory-core/src/factory_core/auth/{__init__,models,jwt,rbac}.py enforcing asymmetric algorithm allowlist (RS256/ES256), strict iss/aud/typ/exp/nbf validation (no implicit azp fallback, rejecting ID tokens on APIs), follow_redirects=False JWKS fetch strictly from configured issuer/jwks_uri ignoring jku/x5u headers with TTL cache + kid-miss cooldown/singleflight lock, Keycloak resource_access/realm_access role mapping, and typed AuthError(401|403) helpers."
    expect:
      frontmatter:
        container: "CNT-FACTORY-AUTH"
        source_path:
          - "packages/factory-core/src/factory_core/auth/__init__.py"
          - "packages/factory-core/src/factory_core/auth/models.py"
          - "packages/factory-core/src/factory_core/auth/jwt.py"
          - "packages/factory-core/src/factory_core/auth/rbac.py"
      body:
        contains:
          - "OidcJwtVerifier"
          - "ROLE_PERMISSIONS"
          - "has_permission"
          - "authorize_headers"
          - "AuthError"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-WEB
    details: "Replace shared-token-only login with Keycloak OIDC Authorization Code + PKCE (S256) flow using Node 22 node:crypto + fetch (split-horizon OIDC_ISSUER_URL + optional OIDC_BACKCHANNEL_URL), encrypt-then-chunk AES-256-GCM HttpOnly SameSite=Strict session cookies with cookie-name/version AAD and mandatory >=32-char CONSOLE_SESSION_SECRET in OIDC mode, Path=/auth/callback Max-Age=300 SameSite=Lax transient cookie, disabling CONSOLE_TRUSTED_USER_HEADER when OIDC is enabled, RP-initiated logout clearing all chunks, access-token forwarding to console-api across all 14 createConsoleApiClient routes (including /setup, /agents, /api/allocations/preview, /api/revisions; never FACTORY_API_TOKEN or untrusted X-Factory-Actor under OIDC), and role-aware UI context; record DEC-CONSOLE-WEB-ENCRYPTED-OIDC-COOKIES (with rejected_alternatives)."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-CONSOLE-WEB-ENCRYPTED-OIDC-COOKIES"
      body:
        contains:
          - "OIDC_ISSUER_URL"
          - "OIDC_BACKCHANNEL_URL"
          - "PKCE"
          - "AES-256-GCM"
          - "initiateOidcLogin"
          - "completeOidcCallback"
          - "refreshOidcSession"
          - "buildOidcLogoutUrl"
  - operation: modify
    target: CLT-FACTORY-CONSOLE
    details: "Bump CLT-FACTORY-CONSOLE to 0.4.0 (sequenced after DLT-2026-022's 0.2.0 and DLT-2026-014's 0.3.0) documenting Keycloak SSO sign-in/logout routes (/auth/login, /auth/callback, /logout), verified principal username + role badges in the sidebar, SSE auth-expiry redirect to /login, and UX-only permission gating on mutating controls including /setup, /index, and /agents."
    expect:
      frontmatter:
        version: "0.4.0"
      body:
        contains:
          - "/auth/login"
          - "/auth/callback"
          - "Keycloak"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-API
    details: "Adopt CNT-FACTORY-AUTH (OidcJwtVerifier + authorize_headers) across both apps/console-api/src/console_api/api/app.py and config_routes.py to verify Keycloak JWT Bearer tokens independently (strict audience eidos-factory-console-api) on every /v1/* route (bounding /v1/events/stream SSE lifetime to token exp), enforce 4-role RBAC (403 fail-closed, requiring admin for config/agent/MCP/provider/harness/repo/allocation/setup/remote-index mutations), record verified actor/roles/auth_method in audit_events.payload (ignoring X-Factory-Actor for OIDC principals), and keep human break-glass FACTORY_API_TOKEN gated by AUTH_ALLOW_BREAK_GLASS_TOKEN separately from internal service-to-service calls."
    expect:
      body:
        contains:
          - "CNT-FACTORY-AUTH"
          - "OidcJwtVerifier"
          - "auth_method"
          - "roles"
  - operation: modify
    target: CMP-CONSOLE-API-APP
    details: "Wire OidcJwtVerifier and per-endpoint Permission checks across create_console_api_app (apps/console-api/src/console_api/api/app.py) and register_config_routes (apps/console-api/src/console_api/api/config_routes.py), adding GET /v1/me, bounding SSE /v1/events/stream to token exp, recording roles + auth_method in audit_events.payload (emitting companion append_audit_event rows in config_routes.py where store-internal delete/rollback helpers accept only actor: str, preserving zero CNT-FACTORY-DB changes), and logging permission_denied audit rows on 403 for mutating console-api routes."
    expect:
      body:
        contains:
          - "OidcJwtVerifier"
          - "authorize_headers"
          - "auth_method"
          - "roles"
          - "permission_denied"
  - operation: modify
    target: CTR-FACTORY-CONSOLE-API
    details: "Bump CTR-FACTORY-CONSOLE-API to 0.5.0 (sequenced after DLT-2026-020's 0.3.0 and DLT-2026-014's 0.4.0) documenting OIDC JWT Bearer auth, per-service audience eidos-factory-console-api, endpoint-to-role/permission matrix covering both ops and config_routes.py runtime configuration endpoints, 403 Forbidden responses, GET /v1/me response schema, SSE exp-bounded lifecycle, and verified audit_events.payload fields (roles, auth_method)."
    expect:
      frontmatter:
        version: "0.5.0"
      body:
        contains:
          - "GET /v1/me"
          - "403"
          - "approver"
          - "viewer"
          - "operator"
          - "admin"
          - "eidos-factory-console-api"
  - operation: modify
    target: CMP-INTAKE-HTTP-APP
    details: "Accept Keycloak OIDC JWT Bearer tokens (strict audience eidos-factory-intake) carrying tickets:write scope (or operator/admin role) alongside service-to-service FACTORY_API_TOKEN on POST /v1/tickets (fail-closed 401/403, structured permission_denied logs since create_intake_app may run without store), preserving HMAC/token webhook verification on /webhooks/github and /webhooks/gitlab."
    expect:
      body:
        contains:
          - "tickets:write"
          - "OidcJwtVerifier"
          - "eidos-factory-intake"
  - operation: modify
    target: CTR-FACTORY-INTAKE-API
    details: "Bump CTR-FACTORY-INTAKE-API to 0.7.0 (sequenced after DLT-2026-020's 0.5.0 and DLT-2026-014's 0.6.0) documenting OIDC JWT Bearer auth with strict audience eidos-factory-intake and tickets:write scope on POST /v1/tickets."
    expect:
      frontmatter:
        version: "0.7.0"
      body:
        contains:
          - "tickets:write"
          - "403"
          - "eidos-factory-intake"
  - operation: modify
    target: CMP-INDEX-SERVICE-CLIENT
    details: "Accept Keycloak OIDC JWT Bearer tokens (strict audience eidos-factory-index) carrying index:read scope (for developer CLI logins) or admin role (for /rebuild) alongside service-to-service FACTORY_API_TOKEN and DLT-2026-014's dedicated non-control INDEX_READ_TOKEN for ephemeral worker sandboxes (structured permission_denied logs, zero DB dependency). Bump CTR-FACTORY-INDEX-API to 0.2.0 as a follow-up once DLT-2026-014 lands so eidos validate stays green."
    expect:
      body:
        contains:
          - "index:read"
          - "OidcJwtVerifier"
          - "eidos-factory-index"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Export updated serve-console-api, serve-intake, and serve-index OIDC configuration options in packages/factory-core/src/factory_core/cli.py."
    expect:
      body:
        contains:
          - "OIDC_ISSUER_URL"
          - "CTR-FACTORY-CLI"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Extend serve-console-api, serve-intake, and serve-index with --oidc-issuer-url, --oidc-jwks-url, --oidc-audience, --oidc-role-client-id, --allow-break-glass-token, and --allow-insecure-http-oidc (allowing startup without FACTORY_API_TOKEN when OIDC is configured and service-to-service token is optional/separate)."
    expect:
      body:
        contains:
          - "CTR-FACTORY-CLI"
          - "0.16.0"
          - "--oidc-issuer-url"
          - "--allow-break-glass-token"
          - "--allow-insecure-http-oidc"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.16.0 (sequenced after DLT-2026-021's 0.14.0 and DLT-2026-014's 0.15.0) documenting OIDC, break-glass, and insecure-HTTP-dev flags/env vars and updated startup fail-closed rules on serve-console-api, serve-intake, and serve-index."
    expect:
      frontmatter:
        version: "0.16.0"
      body:
        contains:
          - "--oidc-issuer-url"
          - "--oidc-jwks-url"
          - "--oidc-audience"
          - "--oidc-role-client-id"
          - "--allow-break-glass-token"
          - "--allow-insecure-http-oidc"
  - operation: modify
    target: CAP-OPERATOR-CONSOLE
    details: "Bump CAP-OPERATOR-CONSOLE to 0.5.0 (sequenced after DLT-2026-022's 0.3.0 and DLT-2026-014's 0.4.0) adding CNT-FACTORY-AUTH / CMP-AUTH-OIDC-RBAC, updating INV-CONSOLE-API-AUTH-FAIL-CLOSED and INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE for dual OIDC + break-glass modes, and registering the five new OIDC/RBAC/Keycloak invariants."
    expect:
      frontmatter:
        version: "0.5.0"
        technical.containers:
          - "CNT-FACTORY-AUTH"
        technical.components:
          - "CMP-AUTH-OIDC-RBAC"
        technical.invariants.id:
          - "INV-CONSOLE-API-AUTH-FAIL-CLOSED"
          - "INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE"
          - "INV-OIDC-JWT-STRICT-VERIFY"
          - "INV-RBAC-ENDPOINT-FAIL-CLOSED"
          - "INV-CONSOLE-OIDC-PKCE-STATE"
          - "INV-AUTH-BREAK-GLASS-GUARDED"
          - "INV-DEPLOY-KEYCLOAK-ISOLATION"
  - operation: modify
    target: CAP-HOSTED-FACTORY-RUNTIME
    details: "Bump CAP-HOSTED-FACTORY-RUNTIME to 0.6.0 (sequenced after DLT-2026-021's 0.4.0 and DLT-2026-014's 0.5.0) registering CNT-FACTORY-AUTH and updating INV-INTAKE-AUTH-FAIL-CLOSED and INV-DEPLOY-ISOLATION for OIDC + scoped egress rules."
    expect:
      frontmatter:
        version: "0.6.0"
        technical.containers:
          - "CNT-FACTORY-AUTH"
        technical.invariants.id:
          - "INV-INTAKE-AUTH-FAIL-CLOSED"
          - "INV-DEPLOY-ISOLATION"
  - operation: modify
    target: INV-CONSOLE-API-AUTH-FAIL-CLOSED
    details: "Update rule so /v1/* (including config_routes.py) fails closed with HTTP 401 when neither a valid OIDC JWT (for audience eidos-factory-console-api) nor an enabled constant-time FACTORY_API_TOKEN is supplied, allowing FACTORY_API_TOKEN to be omitted in OIDC-only deployments."
    expect:
      frontmatter:
        rule: "OIDC"
        test_binding: "apps/console-api/tests/test_console_api.py::test_console_api_auth_fail_closed"
  - operation: modify
    target: INV-INTAKE-AUTH-FAIL-CLOSED
    details: "Update rule so POST /v1/tickets and index-service endpoints fail closed with HTTP 401 when neither a valid OIDC JWT (matching the service's strict audience) nor an enabled constant-time service token (FACTORY_API_TOKEN / INDEX_READ_TOKEN) is supplied."
    expect:
      frontmatter:
        rule: "OIDC"
        test_binding: "apps/intake/tests/test_intake.py::test_intake_bearer_auth_and_webhook_routing"
  - operation: modify
    target: INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE
    details: "Update rule to cover both legacy token verification and OIDC mode: AES-256-GCM encrypted chunked HttpOnly SameSite=Strict session cookies (with short-lived Path=/auth/callback SameSite=Lax transient PKCE cookie only), zero access/refresh tokens or FACTORY_API_TOKEN in client JS or serialized loader data."
    expect:
      frontmatter:
        rule: "AES-256-GCM"
        test_binding: "apps/console/tests/session.server.test.ts::test_session_cookie_security_and_no_token_exposure"
  - operation: modify
    target: INV-DEPLOY-ISOLATION
    details: "Update rule to reflect optional OIDC issuer egress rules on console, console-api, intake, and index-service (keeping worker-sandbox-egress strictly isolated from Keycloak) and keeping S2S FACTORY_API_TOKEN required when internal service-to-service calls are enabled (optional: true only in deployments without S2S token auth)."
    expect:
      frontmatter:
        rule: "Keycloak"
        test_binding: "tests/test_deploy_manifests.py::test_compose_and_kustomize_manifests_valid_and_isolated"
  - operation: add
    target: INV-OIDC-JWT-STRICT-VERIFY
    details: "Bind strict OIDC JWT verification invariant (allowlisted RS256/ES256 only, rejecting alg=none/HS*, bad signature, ID tokens/wrong typ, wrong iss or missing/wrong per-service aud with no azp fallback, expired/nbf tokens with 401, ignoring jku/x5u headers, follow_redirects=False, discovery jwks_uri origin check, and TTL-cached JWKS with kid-miss cooldown/singleflight lock)."
    expect:
      frontmatter:
        rule: "RS256"
        test_binding: "packages/factory-core/tests/test_auth_oidc.py::test_oidc_jwt_verifier_enforces_algo_issuer_aud_and_exp"
  - operation: add
    target: INV-RBAC-ENDPOINT-FAIL-CLOSED
    details: "Bind backend-enforced RBAC matrix invariant across console-api (app.py + config_routes.py), intake, and index-service returning 403 on insufficient role/scope, ignoring untrusted X-Factory-Actor on OIDC principals, recording verified actor/roles/auth_method (plus permission_denied audit_events rows on console-api and structured logs on intake/index-service), and bounding SSE /v1/events/stream to token exp."
    expect:
      frontmatter:
        rule: "403"
        test_binding: "apps/console-api/tests/test_rbac_authorization.py::test_rbac_matrix_enforces_403_and_verified_audit_actor"
  - operation: add
    target: INV-CONSOLE-OIDC-PKCE-STATE
    details: "Bind console-web OIDC PKCE S256, state/nonce validation, Path=/auth/callback Max-Age=300 SameSite=Lax transient cookie cleared on callback, encrypt-then-chunk AES-256-GCM HttpOnly SameSite=Strict session cookies with AAD and trailing-chunk cleanup, mandatory >=32-char CONSOLE_SESSION_SECRET, disabled CONSOLE_TRUSTED_USER_HEADER when OIDC is enabled, safeNextPath blocking /auth/, server-side rejection of token POSTs on /login when break-glass is false, end_session_endpoint origin check, and zero token exposure to client JS or loader data."
    expect:
      frontmatter:
        rule: "PKCE"
        test_binding: "apps/console/tests/oidc.server.test.ts::test_oidc_pkce_state_nonce_and_encrypted_session_cookies"
  - operation: add
    target: INV-AUTH-BREAK-GLASS-GUARDED
    details: "Bind human break-glass token guard disabling interactive FACTORY_API_TOKEN login and human console-api break-glass calls when OIDC_ISSUER_URL is set unless AUTH_ALLOW_BREAK_GLASS_TOKEN=true, keeping internal service-to-service auth distinct, and tagging every break-glass audit event with auth_method='break_glass'."
    expect:
      frontmatter:
        rule: "break_glass"
        test_binding: "apps/console-api/tests/test_rbac_authorization.py::test_break_glass_disabled_when_oidc_configured_and_audited"
  - operation: add
    target: INV-DEPLOY-KEYCLOAK-ISOLATION
    details: "Bind Keycloak realm fixture hygiene (accessTokenLifespan <= 900, PKCE S256 required, distinct per-service audiences, revokeRefreshToken=false for multi-replica SSR refresh safety, no hardcoded production secrets, Compose host port 8180 avoiding intake 8080 / index-service 8081 / console-api 8082 / temporal-ui 8233 / console 3000 collisions) and K8s egress scoping keeping worker-sandbox-egress strictly blocked from Keycloak."
    expect:
      frontmatter:
        rule: "accessTokenLifespan"
        test_binding: "tests/test_deploy_manifests.py::test_keycloak_oidc_manifests_and_realm_fixture"
---
# SpecDelta: Add Keycloak OIDC Login and Role-Based Authorization Across Control Plane

## Problem Statement
Today operator authentication and authorization in `eidos-factory` have five gaps:
1. **Shared secret, self-asserted identity**: `apps/console/app/routes/login.tsx` validates everyone against the single shared `FACTORY_API_TOKEN` and lets users type any `actor` string. `apps/console-api/src/console_api/api/serializers.py` trusts `X-Factory-Actor` directly, so `audit_events.actor` is not bound to a verified identity.
2. **Zero role separation**: Any signed-in user can approve Option 1 SpecDeltas (`approve-spec`), mutate live PostgreSQL 18 agents/MCPs/providers/repos/allocations (`config_routes.py`), trip/reset the global circuit breaker, force-release `delta_locks`, trigger `DeltaArchiveWorkflow`, and cancel/retry tickets.
3. **UI-only auth boundary**: `console-web` checks the cookie and forwards the master `FACTORY_API_TOKEN` to `console-api`, so `console-api` cannot distinguish users or enforce per-user authorization.
4. **No per-user revocation**: Stateless 12-hour cookie sessions cannot revoke one user without rotating `CONSOLE_SESSION_SECRET` / `FACTORY_API_TOKEN` for everyone.
5. **No developer OAuth login for `index-service` / `intake`**: Developers pulling snapshots or calling `POST /v1/embed` (`DLT-2026-014`) and CI callers hitting `POST /v1/tickets` lack individual OIDC-backed identities and scopes.

## Decisions Summary (Recorded on `CNT-FACTORY-AUTH` & `CNT-FACTORY-CONSOLE-WEB` upon Apply)
To avoid `DUPLICATE_DECISION` during `eidos delta verify`, formal `decisions:` entries (including `rejected_alternatives`) live exclusively on their owning containers when implemented:
- **`DEC-AUTH-KEYCLOAK-OIDC-NO-USER-DB`** (`CNT-FACTORY-AUTH`): Delegate user accounts, passwords, MFA/passkeys, lockout, reset flows, LDAP/GitHub/GitLab federation, groups/roles, and session revocation to **Keycloak** (via standard OIDC Discovery + JWKS so any OIDC IdP remains compatible). Keep **zero** local `users`/`passwords`/`user_sessions` tables and **zero** PostgreSQL schema migrations (`audit_events.payload JSONB` already exists). Short access token lifetimes (`accessTokenLifespan: 300` seconds) plus `exp`-bounded SSE connections make role removals and user disables effective within 5 minutes.
- **`DEC-AUTH-FOUR-ROLES-PLUS-SCOPES`** (`CNT-FACTORY-AUTH`): Use four composable Keycloak client roles (`viewer`, `operator`, `approver`, `admin`) plus two narrow non-human service scopes (`index:read`, `tickets:write`) enforced by one framework-agnostic Python module (`packages/factory-core/src/factory_core/auth/`, zero `starlette` dependency). Separating `approver` from `operator` lets leads approve Option 1 `DLT-*` contracts while on-call engineers handle retries/cancels, and reserving `admin` for live agent/MCP/provider/repo/allocation/setup mutations prevents privilege escalation (users may hold multiple roles).
- **`DEC-AUTH-BREAK-GLASS-AND-S2S-SPLIT`** (`CNT-FACTORY-AUTH`): Separate **human break-glass login** (`AUTH_ALLOW_BREAK_GLASS_TOKEN`, disabling interactive `FACTORY_API_TOKEN` login on `/login` and human break-glass calls on `console-api` when `OIDC_ISSUER_URL` is set unless explicitly opted in; tagged `auth_method: "break_glass"`) from **internal service-to-service auth** (`console-api -> index-service /v1/blast-radius`, `worker -> index-service`, and `intake -> index-service /rebuild` keep requiring `FACTORY_API_TOKEN` until a follow-up adds Keycloak `client_credentials` token minting). When `OIDC_ISSUER_URL` is unset, legacy single-user `FACTORY_API_TOKEN` mode remains the default. Ephemeral worker sandboxes keep `DLT-2026-014`'s non-control `INDEX_READ_TOKEN` (never Keycloak client secrets).
- **`DEC-CONSOLE-WEB-ENCRYPTED-OIDC-COOKIES`** (`CNT-FACTORY-CONSOLE-WEB`): Implement OIDC Authorization Code + PKCE (`S256`) using Node 22 built-in `node:crypto` + `fetch` (zero new npm dependencies), with split-horizon `OIDC_ISSUER_URL` (browser redirects) + optional `OIDC_BACKCHANNEL_URL` (SSR discovery/token/refresh/JWKS inside Compose/K8s). Store the transient `state`/`nonce`/`code_verifier` cookie at `Path=/auth/callback; Max-Age=300; HttpOnly; SameSite=Lax` (deleted immediately on callback). Encrypt the authenticated session payload (`access_token`, `refresh_token`, optional `id_token`, `sub`, `username`, `roles`, `exp`) with **encrypt-then-chunk AES-256-GCM** (HKDF-derived key from mandatory `>=32`-char `CONSOLE_SESSION_SECRET` in OIDC mode, cookie-name/version AAD, stale trailing chunk clearing on shrink/logout, `HttpOnly; SameSite=Strict`). Configure `revokeRefreshToken: false` in the realm fixture so parallel React Router SSR loaders across `replicas: 2` never race into `invalid_grant`.

## Role & Permission Matrix (Backend-Enforced, Fail-Closed `403`)

| Endpoint | Service | Audience | Required Role or Scope |
| :--- | :--- | :--- | :--- |
| `GET /healthz` | all | — | Public (no secrets) |
| `GET /v1/me` *(new)* | `console-api` | `eidos-factory-console-api` | Any authenticated principal (`viewer`+) |
| `GET /v1/overview`, `/v1/config`, `/v1/metrics/readiness`, `/v1/tickets`, `/v1/tickets/{id}`, `/v1/locks`, `/v1/waves`, `/v1/circuit-breaker`, `/v1/audit-events`, `/v1/events/stream`, `POST /v1/blast-radius` | `console-api` | `eidos-factory-console-api` | `viewer`, `operator`, `approver`, or `admin` |
| `GET /v1/setup/status`, `/v1/settings`, `/v1/secrets/allowed`, `/v1/repos`, `/v1/providers`, `/v1/harnesses`, `/v1/mcps`, `/v1/mcps/{id}/revisions`, `/v1/agents`, `/v1/agents/{id}/revisions`, `/v1/agents/utilization`, `/v1/allocations`, `POST /v1/allocations/preview` | `console-api` (`config_routes.py`) | `eidos-factory-console-api` | `viewer`, `operator`, `approver`, or `admin` |
| `POST /v1/tickets`, `POST /v1/tickets/{id}/cancel`, `/retry`, `/release-locks`, `/flags`, `POST /v1/waves/run` | `console-api` | `eidos-factory-console-api` | `operator` or `admin` |
| `POST /v1/tickets/{id}/approve-spec` | `console-api` | `eidos-factory-console-api` | `approver` or `admin` |
| `POST /v1/circuit-breaker/trip`, `/reset`, `POST /v1/maintenance/archive` | `console-api` | `eidos-factory-console-api` | `admin` |
| `POST /v1/setup/complete`, `PUT /v1/settings`, `POST/PUT/DELETE /v1/repos*`, `POST/PUT/DELETE /v1/providers*`, `PUT /v1/harnesses/{name}`, `POST/PUT/DELETE /v1/mcps*`, `POST /v1/mcps/{id}/rollback`, `POST/PUT/DELETE /v1/agents*`, `POST /v1/agents/{id}/rollback`, `POST/PUT/DELETE /v1/allocations*` | `console-api` (`config_routes.py`) | `eidos-factory-console-api` | `admin` |
| `POST /v1/tickets` | `intake` | `eidos-factory-intake` | Scope `tickets:write`, role `operator`/`admin`, or S2S `FACTORY_API_TOKEN` |
| `POST /webhooks/github`, `POST /webhooks/gitlab` | `intake` | — | Forge HMAC / webhook token (unchanged) |
| `POST /v1/context`, `POST /v1/blast-radius`, `GET /v1/repos/{repo_id}/index-snapshot`, `POST /v1/embed` | `index-service` | `eidos-factory-index` | Scope `index:read`, role `viewer`/`operator`/`approver`/`admin`, `INDEX_READ_TOKEN`, or S2S `FACTORY_API_TOKEN` |
| `POST /v1/repos/{repo_id}/index-snapshot/rebuild` | `index-service` | `eidos-factory-index` | Role `admin` or S2S `FACTORY_API_TOKEN` (`INDEX_READ_TOKEN` & `index:read` -> `403`) |

`GET /v1/me` response schema: `{ "subject": "<sub string>", "username": "<preferred_username|email|sub>", "issuer": "<iss>", "roles": ["..."], "permissions": ["..."], "auth_method": "oidc|break_glass" }`.

## Proposed Specification Changes
1. **Shared Framework-Agnostic Auth Container (`CNT-FACTORY-AUTH`, `CMP-AUTH-OIDC-RBAC`)**:
   - `packages/factory-core/src/factory_core/auth/models.py`: `Role`, `Permission` enum (including config/admin permissions), `AuthenticatedPrincipal`, `AuthError(status_code=401|403, message)`, `ROLE_PERMISSIONS`, and `AuthConfig` (zero `starlette` imports; accepts `Mapping[str, str]` headers).
   - `packages/factory-core/src/factory_core/auth/jwt.py`: `OidcJwtVerifier` powered by `pyjwt[crypto]>=2.10.0` (MIT; `cryptography` Apache-2.0/BSD-3-Clause — zero LLM SDKs, compatible with `POL-ZERO-LLM-SDKS`). Requires `https://` issuer/JWKS URLs unless `allow_insecure_http_oidc=True`. Uses `httpx` with `follow_redirects=False`, verifies discovery `jwks_uri` matches issuer origin/scheme, ignores `jku`/`x5u` JWT header URLs, caches JWKS with TTL (default 300s) + `kid`-miss cooldown and singleflight lock, strictly allowlists `RS256`/`ES256`, validates `iss`, **strict per-service `aud`** (no implicit `azp` fallback), access-token `typ` (rejects `ID` tokens), `exp`, and `nbf`.
   - `packages/factory-core/src/factory_core/auth/rbac.py`: `has_permission` and `authorize_headers` authenticating OIDC Bearer JWTs, `INDEX_READ_TOKEN` (when permitted), or `FACTORY_API_TOKEN` (distinguishing `auth_method: "service"` vs `"break_glass"`), raising `AuthError(401|403)`.
   - `packages/factory-core/src/factory_core/auth/__init__.py`: re-exports public symbols.
   - Add `"auth"` to `CORE_NON_CLI_SUBPACKAGES` in `tests/test_no_cross_service_imports.py`.
2. **Console Web OIDC Client (`CNT-FACTORY-CONSOLE-WEB`, `CLT-FACTORY-CONSOLE` `0.3.0`)**:
   - Add `apps/console/app/lib/oidc.server.ts` exporting `initiateOidcLogin`, `completeOidcCallback`, `refreshOidcSession`, and `buildOidcLogoutUrl`.
   - Upgrade `apps/console/app/lib/session.server.ts`: mandatory explicit `CONSOLE_SESSION_SECRET` (`>=32` chars) in OIDC mode, encrypt-then-chunk AES-256-GCM cookies with AAD and trailing-chunk cleanup, immediate deletion of transient `Path=/auth/callback` `Max-Age=300` `SameSite=Lax` cookie, and **disable `CONSOLE_TRUSTED_USER_HEADER`** whenever `OIDC_ISSUER_URL` is configured.
   - Add `apps/console/app/routes/{auth.login,auth.callback}.ts`; update `login.tsx` (block `/auth/` in `safeNextPath`; reject shared-token POSTs server-side when OIDC is enabled and `AUTH_ALLOW_BREAK_GLASS_TOKEN` is false), `logout.tsx` (clear all chunks + transient cookie, RP-initiated logout), `api.server.ts` (forward user `accessToken` Bearer header instead of `FACTORY_API_TOKEN`/`X-Factory-Actor` under OIDC), and **all 14 `createConsoleApiClient` route call sites** (`api.blast-radius.ts`, `api.events.ts`, `api.allocations.preview.ts`, `api.revisions.ts`, `approvals.tsx`, `audit.tsx`, `console-layout.tsx`, `locks.tsx`, `mission-control.tsx`, `setup.tsx`, `agents.tsx`, `ticket-detail.tsx`, `tickets.tsx`, `waves.tsx`), passing `permissions` via outlet context, gating `/setup` completion and `/agents` mutating actions to `admin`, and redirecting to `/login` when SSE `/api/events` returns `401`.
3. **Service Integration (`console-api`, `intake`, `index-service`, `cli.py`)**:
   - `console-api`: replace `_check_bearer_auth`/`_extract_actor` across **both** `apps/console-api/src/console_api/api/app.py` and `apps/console-api/src/console_api/api/config_routes.py` with `authorize_headers`, add `GET /v1/me`, bound `/v1/events/stream` SSE lifetime to token `exp`, standardize `audit_events.payload` on `{ "auth_method": ..., "roles": [...] }` (emitting companion `append_audit_event` rows in `config_routes.py` for store-internal `delete_mcp_server`/`rollback_mcp_server`/`delete_agent_profile`/`rollback_agent_profile` calls so `CNT-FACTORY-DB` stays unchanged), and emit `permission_denied` `audit_events` rows on `403` for mutating endpoints.
   - `intake`: accept OIDC JWT Bearer (`aud=eidos-factory-intake`, `tickets:write` scope or `operator`/`admin` role) alongside S2S `FACTORY_API_TOKEN` on `POST /v1/tickets`; emit structured `permission_denied` logs.
   - `index-service`: accept OIDC JWT Bearer (`aud=eidos-factory-index`, `index:read` scope or `viewer`+ role on read/snapshot/embed; `admin` role on `/rebuild`) alongside S2S `FACTORY_API_TOKEN` and `INDEX_READ_TOKEN`; emit structured `permission_denied` logs.
   - `cli.py`: expose `--oidc-issuer-url`, `--oidc-jwks-url`, `--oidc-audience`, `--oidc-role-client-id`, `--allow-break-glass-token`, and `--allow-insecure-http-oidc` on `serve-console-api`, `serve-intake`, and `serve-index`.
4. **Keycloak Compose Profile, Realm Fixture & Kubernetes Manifests**:
   - Add `deploy/keycloak/eidos-factory-realm.json` (realm `eidos-factory`, confidential client `eidos-factory-console` with PKCE `S256` and `revokeRefreshToken: false`, public PKCE/device-flow client `eidos-cli`, CI service-account template, 4 roles, `index:read` & `tickets:write` scopes, distinct per-service audience mappers, `accessTokenLifespan: 300`, `ssoSessionIdleTimeout: 1800`, `ssoSessionMaxLifespan: 43200`, zero hardcoded production secrets).
   - Add optional `keycloak` service behind `profiles: ["keycloak"]` in `deploy/compose/docker-compose.yml` mapped to **`127.0.0.1:8180:8080`** (avoiding collisions with `intake:8080`, `index-service:8081`, `console-api:8082`, `temporal-ui:8233`, `console:3000`) plus env vars in `deploy/compose/.env.example` (updating the `CONSOLE_SESSION_SECRET` note for `>=32` chars in OIDC mode; keeping `FACTORY_API_TOKEN` required `:?` for S2S Compose calls matching `tests/test_deploy_manifests.py`).
   - Update `deploy/k8s/base/{console,console-api,intake,index-service,configmap,secret.example,networkpolicy}.yaml` (keeping `FACTORY_API_TOKEN` mounted for internal S2S calls until `client_credentials` token minting is implemented, adding explicit external HTTPS `443` non-RFC1918 egress rules on `console-egress` and `intake-egress` plus documenting an in-cluster Keycloak podSelector/CIDR egress overlay, and keeping `worker-sandbox-egress` strictly isolated from Keycloak).

## Security & Trust Boundary
- **Algorithm Confusion, Replay & SSRF Safety**: Reject `alg: none` and `HS*`, enforce strict per-service `aud` (no `azp` fallback), reject `ID` tokens on APIs, ignore `jku`/`x5u` headers, set `follow_redirects=False`, validate `jwks_uri` origin/scheme against issuer, require HTTPS unless `allow_insecure_http_oidc=True`, and throttle `kid`-miss JWKS refreshes with cooldown + singleflight lock.
- **CSRF, Open Redirect & Cookie Security**: PKCE `S256` + `state` + `nonce`, `safeNextPath` blocking `/login`/`/logout`/`/auth/`, `Path=/auth/callback` `Max-Age=300` `SameSite=Lax` transient cookie cleared immediately, encrypt-then-chunk AES-256-GCM `HttpOnly; SameSite=Strict` session cookies with AAD and trailing-chunk cleanup, disabled `CONSOLE_TRUSTED_USER_HEADER` under OIDC, and zero tokens in client JS or loader payloads.
- **Runtime Config Privilege Boundary**: All PostgreSQL 18 runtime-config mutation endpoints in `config_routes.py` (`/v1/setup/complete`, `/v1/settings`, `/v1/repos*`, `/v1/providers*`, `/v1/harnesses*`, `/v1/mcps*`, `/v1/agents*`, `/v1/allocations*`, rollbacks) require `admin`, closing privilege escalation to sandbox env var names, MCP URLs, and agent prompts.
- **Zero Worker Keycloak Secrets & Zero LLM SDKs (`POL-ZERO-LLM-SDKS`)**: Worker sandboxes never receive Keycloak client secrets or `FACTORY_API_TOKEN`; `pyjwt[crypto]` adds JWT/cryptographic primitives only.

## Sequencing & Dependencies
- **`DLT-2026-013`, `DLT-2026-015`, `DLT-2026-018`, `DLT-2026-019`, `DLT-2026-020`, `DLT-2026-021`, `DLT-2026-022`**: Already applied on `main` (`67c4ddc`).
- **Apply `DLT-2026-016` after `DLT-2026-014`** (and before `DLT-2026-017`): `CTR-FACTORY-CONSOLE-API` `0.5.0`, `CTR-FACTORY-INTAKE-API` `0.7.0`, `CTR-FACTORY-CLI` `0.16.0`, `CLT-FACTORY-CONSOLE` `0.4.0`, `CAP-OPERATOR-CONSOLE` `0.5.0`, `CAP-HOSTED-FACTORY-RUNTIME` `0.6.0`. **Pre-apply step after `DLT-2026-014` lands:** add the `modify CTR-FACTORY-INDEX-API -> 0.2.0` mutation entry to `mutations:` here (omitted while both deltas remain unapplied so `eidos validate` has zero broken references) before running `eidos delta verify`/`apply` on `DLT-2026-016`.

## Non-Goals
- No local `users` table, password hashing, signup, password reset, or MFA UI inside `eidos-factory`.
- No local `user_sessions` or `api_tokens` PostgreSQL migrations (zero `CNT-FACTORY-DB` changes).
- No per-repository RBAC management UI in Phase 1.
- No removal of `FACTORY_API_TOKEN` break-glass / zero-IdP single-user Compose mode.
- No LLM gateway proxy (`DEC-SYS-NO-AI-GATEWAY`) or LLM SDK dependencies (`POL-ZERO-LLM-SDKS`).
- No upstream `eidos-ai` changes in this delta.

## Implementation Plan
1. **Shared Auth Library (`CNT-FACTORY-AUTH`, `CMP-AUTH-OIDC-RBAC`, `ARCH-EIDOS-FACTORY`)**: Add `pyjwt[crypto]>=2.10.0` to `packages/factory-core/pyproject.toml` (regenerate `uv.lock`; verify `INV-POL-ZERO-LLM-SDKS`; zero `starlette` dependency). Implement `packages/factory-core/src/factory_core/auth/{__init__,models,jwt,rbac}.py`, add `"auth"` to `CORE_NON_CLI_SUBPACKAGES` in `tests/test_no_cross_service_imports.py`, and update `eidos/architecture/system-architecture.md` + new container/component specs.
2. **Console API, Intake & Index Service Integration (`CNT-FACTORY-CONSOLE-API`, `CMP-CONSOLE-API-APP`, `CTR-FACTORY-CONSOLE-API`, `CMP-INTAKE-HTTP-APP`, `CTR-FACTORY-INTAKE-API`, `CMP-INDEX-SERVICE-CLIENT`)**: Wire `OidcJwtVerifier` + `authorize_headers` into `apps/console-api/src/console_api/api/{app,config_routes,serializers}.py` + `services/clients.py` (adding `GET /v1/me`, `exp`-bounded SSE, verified `auth_method`/`roles`/`permission_denied` `audit_events.payload`, admin gating on `config_routes.py` mutations; updating `openapi.yaml` `0.5.0`), `apps/intake/src/intake/api/{app,openapi.yaml}` (`0.7.0`), and `apps/index-service/src/index_service/{services/service,api/app,api/openapi.yaml}` (bump `CTR-FACTORY-INDEX-API` to `0.2.0` once `DLT-2026-014` lands).
3. **CLI Wiring (`CNT-FACTORY-CLI`, `CMP-FACTORY-CLI-APP`, `CTR-FACTORY-CLI`)**: Extend `serve-console-api`, `serve-intake`, and `serve-index` in `packages/factory-core/src/factory_core/cli.py` with OIDC/break-glass/insecure-HTTP flags.
4. **Console Web OIDC Flow & Role-Aware UI (`CNT-FACTORY-CONSOLE-WEB`, `CLT-FACTORY-CONSOLE`)**: Implement `apps/console/app/lib/oidc.server.ts`, upgrade `session.server.ts` and `api.server.ts`, add `apps/console/app/routes/{auth.login,auth.callback}.ts` + register in `apps/console/app/routes.ts`, update `login.tsx`, `logout.tsx`, and all `createConsoleApiClient` call sites (including `setup.tsx`, `remote-index.tsx`, `agents.tsx`, `api.allocations.preview.ts`, `api.revisions.ts`), SSE `401` redirect to `/login`, and role-aware disabled controls.
5. **Keycloak Realm Fixture & Deploy Manifests**: Add `deploy/keycloak/eidos-factory-realm.json`, optional `keycloak` Compose profile (`127.0.0.1:8180:8080`) in `deploy/compose/docker-compose.yml` + `.env.example`, and update `deploy/k8s/base/{console,console-api,intake,index-service,configmap,secret.example,networkpolicy}.yaml`.
6. **Capabilities, Invariants, Tests & Gates (`CAP-OPERATOR-CONSOLE`, `CAP-HOSTED-FACTORY-RUNTIME`, `INV-*`)**:
   - Update `operator-console.md` (`0.5.0`) and `hosted-factory-runtime.md` (`0.6.0`), revising `INV-CONSOLE-API-AUTH-FAIL-CLOSED`, `INV-INTAKE-AUTH-FAIL-CLOSED`, `INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE`, and `INV-DEPLOY-ISOLATION`.
   - Update `apps/console-api/tests/{test_console_api,test_db_config_api}.py`, `apps/intake/tests/test_intake.py`, `tests/test_deploy_manifests.py`, and `apps/console/tests/{api.server.test.ts,login.test.ts,routes.test.tsx,session.server.test.ts,agents-hub.test.tsx}`.
   - Add `packages/factory-core/tests/test_auth_oidc.py::test_oidc_jwt_verifier_enforces_algo_issuer_aud_and_exp` (`INV-OIDC-JWT-STRICT-VERIFY`).
   - Add `apps/console-api/tests/test_rbac_authorization.py::test_rbac_matrix_enforces_403_and_verified_audit_actor` (`INV-RBAC-ENDPOINT-FAIL-CLOSED`) and `test_break_glass_disabled_when_oidc_configured_and_audited` (`INV-AUTH-BREAK-GLASS-GUARDED`).
   - Add `apps/console/tests/oidc.server.test.ts::test_oidc_pkce_state_nonce_and_encrypted_session_cookies` (`INV-CONSOLE-OIDC-PKCE-STATE`).
   - Add `tests/test_deploy_manifests.py::test_keycloak_oidc_manifests_and_realm_fixture` (`INV-DEPLOY-KEYCLOAK-ISOLATION`).
   - Run `eidos delta verify DLT-2026-016`, fresh adversarial diff review, `eidos delta apply DLT-2026-016`, and final `eidos drift --uncommitted --json`.
