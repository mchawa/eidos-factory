---
type: tech/container
id: CNT-WEB-CONSOLE
title: "React Router v8 SSR Operator Web Console"
status: active
container_type: web_app
runtime: "Node 22 / React Router v8 SSR / React 19 / TypeScript"
source_path:
  - "apps/web-console/app"
  - "apps/web-console/server.mjs"
  - "apps/web-console/server.d.mts"
domain: DOM-REMOTE-INDEXING
tier: presentation

contracts:
  provides: []
  consumes:
    - "CTR-API-INDEX"

decisions:
  - id: DEC-WEB-CONSOLE-CUSTOM-SERVER-PORTAL-REDACTION
    title: "Replace react-router-serve With Custom server.mjs for Portal Ticket Redaction and Security Headers"
    decision: "Serve the production React Router v8 SSR bundle with a minimal zero-extra-dependency Node HTTP server (apps/web-console/server.mjs built on Node built-ins and @react-router/node createRequestListener, dropping @react-router/serve and morgan) that redacts /portal/<ticket> paths and v1.<payload>.<sig> tokens from access logs, enforces global Cache-Control: no-store plus X-Frame-Options: DENY, Content-Security-Policy: frame-ancestors 'none', X-Content-Type-Options: nosniff, and Referrer-Policy: no-referrer on console HTML/data responses while preserving portal-proxy.ts sandbox CSP on /portal/* and immutable caching on /assets/*."
    rationale: "Eliminates verbatim logging of bearer-equivalent signed portal capability tickets by morgan('tiny') and prevents authenticated console pages and reveal-once token responses from being cached or clickjacked without adding Express or third-party middleware."
    rejected_alternatives:
      - option: "Keep @react-router/serve and attempt to redact portal URLs solely at a reverse proxy"
        reason_rejected: "Leaves container stdout logs leaking raw portal tickets directly from Node/morgan regardless of ingress configuration."
      - option: "Add Express + custom morgan tokens to apps/web-console"
        reason_rejected: "Adds unnecessary runtime dependencies when @react-router/node createRequestListener already attaches directly to Node's native http.createServer."
    graduated_from: DLT-2027-006-HARDEN-SECURITY-DAD1
---
# Container: React Router v8 SSR Operator Web Console

## Architectural Boundary
Standalone full-stack React Router v8 SSR web application (`apps/web-console/`, `@eidos-factory/web-console`, default port `3000`, served via custom `server.mjs` with portal ticket log redaction and global security/`no-store` headers, centralized typed server env parsing in `app/config/env.server.ts` including opt-in `CONSOLE_TRUST_PROXY_HEADERS`, `config/.env.example`, and `scripts/.gitkeep`, packaged via `apps/web-console/Dockerfile` with Node 22 + pnpm `12.21.0`, `USER 1000:1000`, `readOnlyRootFilesystem: true`, zero `DATABASE_URL` or Forge tokens, and zero external Google Fonts) rendering `CLT-FACTORY-CONSOLE` (`SCR-LOGIN`, `SCR-REMOTE-INDEX`, `SCR-JOBS-QUEUE`, `SCR-API-TOKENS`, `SCR-SERVER-SETTINGS`) using Tailwind CSS v4 (devDependency) and Radix shadcn/ui mapped to `DS-FACTORY-CONSOLE` W3C design tokens.

Communicates directly with `CNT-API-INDEX` `/v1/admin/*` (including `/v1/admin/credentials*` under `/settings?tab=credentials` and `/v1/admin/discovery-sources*` for GitHub Org / GitLab Group auto-discovery under `/settings?tab=discovery`) and read-only `/v1/repos/{repo_id}/snapshots` and `/v1/repos/{repo_id}/portal/ticket` over server-side loaders and actions (`ApiIndexClient` in `app/lib/api.server.ts` mapping mid-body stream errors cleanly to `ApiIndexError(503)` and preserving HTTP 400 bulk-import `errors[]`, DTOs in `app/lib/types.ts`, and validators in `app/lib/validation.ts` syncing `DENIED_SECRET_ENV_PREFIXES` with `CNT-FACTORY-SECURITY`). Fails closed on startup and every request when `CONSOLE_SESSION_SECRET` is unset or shorter than 32 characters; seals validated admin tokens inside stateless HKDF-SHA256 + AES-256-GCM `HttpOnly; SameSite=Strict` cookies (`__Host-eidos_web_console_session` when secure, first-match-wins cookie parsing defeating subdomain cookie tossing, legacy fallback cleared via `clearSessionCookies`) with fresh 12-byte IVs and authenticated `exp` timestamps so admin tokens never cross into browser JavaScript (`INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK`). Enforces `assertSameOriginMutation` (`Sec-Fetch-Site: same-origin` or exact `Origin` match -> `403`) on all mutating `POST` actions, `POST`-only `/logout` (`Expires=Thu, 01 Jan 1970 00:00:00 GMT`), auto-clear on upstream `401`/`403`, explicit `Cache-Control: no-store` on reveal-once `POST /tokens`, `ConsoleRouteErrorBoundary` shell retention on child loader `503`s, per-row fetchers with in-flight disable across mutations, out-of-range page recovery, WCAG 2.2 keyboard/ARIA controls, redirect guards against `//` normalization bypasses, bulk JSON/YAML import validation (`parseBulkReposInput`), full 4-mode auth editor in `RepoEditorSheet` (with immutable `forge` on edit), authenticated `routes/repo-portal-open.ts`, on-demand `routes/repo-snapshots.ts`, cookie-free `routes/portal-proxy.ts` (using `resolvePortalProxyOrigin` backed by `CONSOLE_PUBLIC_ORIGIN` and opt-in `CONSOLE_TRUST_PROXY_HEADERS`), and unauthenticated `/healthz`.

## Public Surface
- `ApiIndexClient`
- `ApiIndexError`
- `BulkImportItemError`
- `ConsoleRouteErrorBoundary`
- `HOST_SESSION_COOKIE_NAME`
- `TokenStatusFilter`
- `createApiIndexClient`
- `rethrowIfAuthError`
- `assertSameOriginMutation`
- `createSessionCookie`
- `readAdminSession`
- `clearSessionCookie`
- `clearSessionCookies`
- `getSessionCookieName`
- `requireAdminSession`
- `redirectToLoginClearingSession`
- `assertSessionSecretConfigured`
- `isTrustProxyHeadersEnabled`
- `loadWebConsoleEnvConfig`
- `resolveApiIndexUrl`
- `resolveConsolePublicOrigin`
- `resolvePortalProxyOrigin`
- `WebConsoleEnvConfig`
- `parseBulkReposInput`
- `buildSandboxedPortalCsp`
- `MAX_TRACKED_BRANCHES`
- `containsPemMaterial`
- `parseTrackedBranchesInput`
- `validateBranchPattern`
- `validateCredentialName`
- `validateSnapshotSha`
- `validateSecretFileRef`
- `validateOrgOrGroup`
- `parseTopicFilterInput`
- `validateDiscoveryRegex`
- `validateDiscoveryApiBaseUrl`
- `discoveryStatusTone`
