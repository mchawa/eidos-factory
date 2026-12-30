# Eidos Factory Web Console (`apps/web-console/`)

Standalone React Router v8 SSR Operator Web Console (`CNT-WEB-CONSOLE`, `@eidos-factory/web-console`) communicating directly with `apps/api-index` (`/v1/admin/*`, default `:8081`). Zero PostgreSQL access, zero Forge credentials, zero LLM/ML SDKs.

## Environment Variables

Template: [`config/.env.example`](config/.env.example) · Typed server loader: [`app/config/env.server.ts`](app/config/env.server.ts).

| Variable | Required | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `API_INDEX_URL` | No | `http://127.0.0.1:8081` | Base URL of `apps/api-index` (`CNT-API-INDEX`). |
| `CONSOLE_SESSION_SECRET` | **Yes** | — | Secret (`>= 32` chars) used with HKDF-SHA256 + AES-256-GCM to seal `HttpOnly; SameSite=Strict` operator session cookies. Server fails closed if unset or `< 32` chars. |
| `CONSOLE_COOKIE_SECURE` | No | `true` in production | Set `false` only for local non-TLS HTTP development. |
| `PORT` | No | `3000` | HTTP port bound by `react-router-serve`. |

## Routes

- `/healthz` — Liveness probe (`200`, zero upstream DB dependency)
- `/login` & `POST /logout` — Admin token sign-in (verifies against `/v1/admin/overview`) & POST-only session clear (`Expires=Thu, 01 Jan 1970 00:00:00 GMT`)
- `/` — Overview KPIs, multi-repo table (search/filter/pagination for 100+ repos), Add/Edit/Delete Repo, Bulk JSON/YAML Import, Rebuild Now, and copyable `eidos/eidos.yaml` & webhook snippets
- `/jobs` — Live `index_jobs` queue with status filters, worker leases, error diagnostics, Retry, and Cancel
- `/tokens` — DB-managed SHA-256 API Token Manager (`read`/`admin`, `all_repos`/`selected_repos`, reveal-once delivery, revocation)
- `/settings` — Global `server_settings`, RustFS/S3 & `svc-embed` health summary, and append-only `audit_events` log

## Development & Verification

```bash
pnpm install
pnpm run dev
pnpm run typecheck
pnpm run test
pnpm run build
```
