# Eidos Factory Web Console (`apps/web-console/`)

Standalone React Router v8 SSR Operator Web Console (`CNT-WEB-CONSOLE`, `@eidos-factory/web-console`) communicating directly with `apps/api-index` (`/v1/admin/*`, `/v1/repos/{id}/snapshots`, `/v1/repos/{id}/portal/ticket`, default `:8081`). Served in production via custom `server.mjs` (redacting `/portal/<ticket>` access logs and enforcing global `Cache-Control: no-store` and security headers). Zero PostgreSQL access, zero Forge credentials, zero external fonts, zero LLM/ML SDKs.

## Environment Variables

Template: [`config/.env.example`](config/.env.example) · Typed server loader: [`app/config/env.server.ts`](app/config/env.server.ts).

| Variable | Required | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `API_INDEX_URL` | No | `http://127.0.0.1:8081` | Base URL of `apps/api-index` (`CNT-API-INDEX`). |
| `CONSOLE_SESSION_SECRET` | **Yes** | — | Secret (`>= 32` chars) used with HKDF-SHA256 + AES-256-GCM to seal `HttpOnly; SameSite=Strict` operator session cookies (`__Host-`-prefixed when secure, parsed first-match-wins). Server fails closed if unset or `< 32` chars. |
| `CONSOLE_COOKIE_SECURE` | No | `true` in production | Set `false` only for local non-TLS HTTP development. |
| `CONSOLE_PUBLIC_ORIGIN` | No | — | Optional bare `http://` or `https://` public origin used for `/portal/:ticket/*` CSP directives behind reverse proxies. |
| `CONSOLE_TRUST_PROXY_HEADERS` | No | `false` | Opt-in trust of `X-Forwarded-Host`/`X-Forwarded-Proto` for Portal CSP origin derivation when `CONSOLE_PUBLIC_ORIGIN` is unset. |
| `PORT` | No | `3000` | HTTP port bound by `server.mjs`. |

## Routes

- `/healthz` — Liveness probe (`200`, zero upstream DB dependency)
- `/login` & `POST /logout` — Admin token sign-in (verifies against `/v1/admin/overview`) & CSRF-checked POST-only session clear (`Expires=Thu, 01 Jan 1970 00:00:00 GMT`)
- `/` — Overview KPIs, multi-branch repository table (search/filter/pagination for 100+ repos), Add/Edit/Delete Repo (4-mode auth editor with credential profiles & GitHub App refs), Bulk JSON/YAML Import (with per-item HTTP 400 error display), per-branch Rebuild Now, Open Portal & on-demand Portal History drawer, and copyable `eidos/eidos.yaml` & webhook snippets
- `/repos/:repoId/portal` & `/repos/:repoId/snapshots` — Authenticated portal ticket launcher (`?branch=&sha=`) and on-demand snapshot history proxy
- `/portal/:ticket/*` — Cookie-free sandboxed static Eidos Portal proxy (ticket redacted in `server.mjs` access logs)
- `/jobs` — Live `index_jobs` queue with status/repo filters, worker leases, error diagnostics, per-row Retry, and Cancel
- `/tokens` — Paginated/filtered DB-managed SHA-256 API Token Manager (`read`/`admin`, `all_repos`/`selected_repos` with searchable repo picker, reveal-once `Cache-Control: no-store` delivery, per-row revocation)
- `/settings` — Tabbed console covering **Settings & Audit** (global `server_settings`, PostgreSQL/RustFS/`svc-embed` health, append-only `audit_events`), **Credentials** (`forge_credentials` PAT & GitHub App profiles), and **Discovery** (`discovery_sources` GitHub Org / GitLab Group auto-discovery)

## Development & Verification

```bash
pnpm install
pnpm run dev
pnpm run typecheck
pnpm run test
pnpm run build
```
