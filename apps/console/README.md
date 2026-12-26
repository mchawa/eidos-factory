# Eidos Factory Operator Console (`apps/console/`)

Standalone full-stack React Router SSR operator control tower (`CNT-FACTORY-CONSOLE-WEB`) communicating over the internal network with `CNT-FACTORY-CONSOLE-API` (`eidos-factory serve-console-api`, default `:8082`).

## Environment Variables

| Variable | Required | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `CONSOLE_API_URL` | No | `http://127.0.0.1:8082` | Base URL of `CNT-FACTORY-CONSOLE-API`. |
| `FACTORY_API_TOKEN` | Yes | — | Control-plane Bearer token verified server-side and attached to upstream API calls (never exposed to browser JS). |
| `CONSOLE_SESSION_SECRET` | Recommended | Derived from `FACTORY_API_TOKEN` | Signing secret (`>= 16` chars) for `HttpOnly; SameSite=Strict` operator session cookies. |
| `CONSOLE_COOKIE_SECURE` | No | `true` in production | Set `false` for local non-TLS Docker Compose development. |
| `CONSOLE_TRUSTED_USER_HEADER` | No | — | Optional forward-auth header (e.g. `X-Forwarded-User`) behind OAuth2 Proxy / Authelia. |
| `TEMPORAL_UI_URL` | No | — | Optional companion link to Temporal UI in sidebar. |
| `EIDOS_PORTAL_URL` | No | — | Optional companion link to Eidos Living Portal in sidebar. |

## Development & Verification

```bash
pnpm install --frozen-lockfile
pnpm run dev
pnpm run typecheck
pnpm run test
pnpm run build
```
