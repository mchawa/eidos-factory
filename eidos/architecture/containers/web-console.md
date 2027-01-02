---
type: tech/container
id: CNT-WEB-CONSOLE
title: "React Router v8 SSR Operator Web Console"
status: active
container_type: web_app
runtime: "Node 22 / React Router v8 SSR / React 19 / TypeScript"
source_path: "apps/web-console/app"
domain: DOM-REMOTE-INDEXING
tier: presentation

contracts:
  provides: []
  consumes:
    - "CTR-API-INDEX"
---
# Container: React Router v8 SSR Operator Web Console

## Architectural Boundary
Standalone full-stack React Router v8 SSR web application (`apps/web-console/`, `@eidos-factory/web-console`, default port `3000`, with centralized typed server env parsing in `app/config/env.server.ts`, `config/.env.example`, and `scripts/.gitkeep`, packaged via `apps/web-console/Dockerfile` with Node 22 + pnpm `12.21.0`, `USER 1000:1000`, zero `DATABASE_URL` or Forge tokens) rendering `CLT-FACTORY-CONSOLE` (`SCR-LOGIN`, `SCR-REMOTE-INDEX`, `SCR-JOBS-QUEUE`, `SCR-API-TOKENS`, `SCR-SERVER-SETTINGS`) using Tailwind CSS v4 and Radix shadcn/ui mapped to `DS-FACTORY-CONSOLE` W3C design tokens.

Communicates directly with `CNT-API-INDEX` `/v1/admin/*` (including `/v1/admin/credentials*` under `/settings?tab=credentials` and `/v1/admin/discovery-sources*` for GitHub Org / GitLab Group auto-discovery under `/settings?tab=discovery`) and read-only `/v1/repos/{repo_id}/snapshots` and `/v1/repos/{repo_id}/portal/ticket` over server-side loaders and actions (`ApiIndexClient` in `app/lib/api.server.ts`, DTOs in `app/lib/types.ts`, and validators in `app/lib/validation.ts`, including `createPortalTicket`, `listRepoSnapshots`, `validateSnapshotSha`, and credential CRUD methods). Fails closed on startup and every request when `CONSOLE_SESSION_SECRET` is unset or shorter than 32 characters; seals validated admin tokens inside stateless HKDF-SHA256 + AES-256-GCM `HttpOnly; SameSite=Strict` cookies with fresh 12-byte IVs and authenticated `exp` timestamps so admin tokens never cross into browser JavaScript (`INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK`). Enforces `POST`-only `/logout` (`Expires=Thu, 01 Jan 1970 00:00:00 GMT`), auto-clears cookies on upstream `401`/`403`, guards post-login redirects against `//` normalization bypasses, preserves and validates `credential_profile_id`, GitHub App credential refs, and `tracked_branches` in bulk JSON/YAML imports (`parseBulkReposInput`, rejecting raw PEMs, profile+inline conflicts, and PAT conflicts), renders a full 4-mode auth editor (**None**, **Credential Profile**, **Inline PAT**, **Inline GitHub App**) in `RepoEditorSheet` and profile/`webhook_token_env` selectors in Discovery Source sheets, serves authenticated `routes/repo-portal-open.ts` (`/repos/:repoId/portal?branch=...&sha=...`) ticket redirects, authenticated on-demand `routes/repo-snapshots.ts` (`/repos/:repoId/snapshots`) history JSON proxying, and cookie-free `routes/portal-proxy.ts` (`/portal/:ticket/*`) proxying (exporting `action()` returning `405` with defensive headers on all three routes, stripping `Cookie`, `Authorization`, and `Set-Cookie`, omitting `Content-Length` when upstream sends `Content-Encoding`, and rewriting HTML `Content-Security-Policy` to `sandbox allow-scripts` without `allow-same-origin` using `resolvePortalProxyOrigin` backed by `CONSOLE_PUBLIC_ORIGIN` / TLS proxy headers), and exposes an unauthenticated `/healthz` liveness route.

## Public Surface
- `ApiIndexClient`
- `ApiIndexError`
- `createApiIndexClient`
- `rethrowIfAuthError`
- `createSessionCookie`
- `readAdminSession`
- `clearSessionCookie`
- `requireAdminSession`
- `redirectToLoginClearingSession`
- `assertSessionSecretConfigured`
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
