# `web-console` Reference

## Directory layout

| Path | Responsibility |
| --- | --- |
| `config/.env.example` | Per-service environment variable template (zero database or Forge credentials) |
| `scripts/` | App-scoped helper scripts (reserved via `.gitkeep`) |
| `app/config/env.server.ts` | Centralized typed server environment parser & fail-closed validation (`API_INDEX_URL`, `CONSOLE_SESSION_SECRET`, `CONSOLE_COOKIE_SECURE`, `CONSOLE_PUBLIC_ORIGIN`, `CONSOLE_TRUST_PROXY_HEADERS`, `PORT`) |
| `app/entry.server.tsx` | SSR response renderer enforcing global `Cache-Control: no-store` and defensive security headers on console responses |
| `app/routes/` | React Router v8 SSR routes (`/`, `/jobs`, `/tokens`, `/settings` with Settings/Audit, Credentials, and Discovery tabs, `/login`, `POST /logout`, `/healthz`, authenticated `/repos/:repoId/portal?branch=...&sha=...` ticket launcher, authenticated on-demand `/repos/:repoId/snapshots` history proxy, and cookie-free sandboxed `/portal/:ticket` & `/portal/:ticket/*` proxy) |
| `app/components/` | Reusable UI components and Radix-backed shadcn/ui primitives mapped to `DS-FACTORY-CONSOLE` tokens (including `ConsoleRouteErrorBoundary` retaining the console shell on child loader `503`s) |
| `app/lib/session.server.ts` | Fail-closed HKDF-SHA256 + AES-256-GCM stateless `HttpOnly; SameSite=Strict` session cookie management (`__Host-` prefixed when secure, first-match-wins cookie parsing, `assertSameOriginMutation` CSRF guard) |
| `app/lib/api.server.ts` | Direct server-side `ApiIndexClient` for `api-index` `/v1/admin/*` (including `/v1/admin/credentials`), `/v1/repos/{repo_id}/snapshots`, and `/v1/repos/{repo_id}/portal/ticket` endpoints (mapping body-read failures to `503` and preserving HTTP `400` bulk-import `errors[]`) |
| `app/lib/bulk-import.ts` | Zero-dependency JSON/YAML bulk repository manifest parser & validator (up to 500 repos, supporting `credential_profile_id` mutual exclusivity) |
| `server.mjs` | Minimal Node HTTP production SSR entrypoint built on `@react-router/node` redacting `/portal/<ticket>` paths from access logs and setting global security/`no-store` headers |
| `Dockerfile` | Hardened `node:22-slim` + pnpm `12.21.0` non-root (`UID 1000:1000`), root-owned `/app`, read-only-root container running `node ./server.mjs ./build/server/index.js` |

## Environment variables

See `apps/web-console/config/.env.example` (validated at runtime by `app/config/env.server.ts`):

- `API_INDEX_URL` — base URL of `api-index` (default `http://127.0.0.1:8081`).
- `CONSOLE_SESSION_SECRET` — required secret (`>= 32` chars) sealing operator cookies; server fails closed if missing or too short.
- `CONSOLE_COOKIE_SECURE` — set `true` behind TLS (`false` only for localhost HTTP); also upgrades proxied Portal CSP scheme to `https:` behind TLS termination.
- `CONSOLE_PUBLIC_ORIGIN` — optional bare `http://` or `https://` public origin (e.g. `https://console.example.com`) used for `/portal/:ticket/*` CSP `script-src`/`style-src`/`connect-src` directives behind reverse proxies.
- `CONSOLE_TRUST_PROXY_HEADERS` — opt-in boolean (default `false`); set `true` only behind a trusted reverse proxy that strips client-supplied `X-Forwarded-Host` / `X-Forwarded-Proto` headers when `CONSOLE_PUBLIC_ORIGIN` is unset.
- `PORT` — HTTP server port bound by `server.mjs` (default `3000`).
