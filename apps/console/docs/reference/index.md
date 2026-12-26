# `console` Reference

## Directory layout

| Path | Responsibility |
| --- | --- |
| `app/routes/` | React Router SSR routes (overview, tickets, approvals, locks, waves, audit, settings, login, BFF API proxies) |
| `app/components/` | UI components including `SubmitTicketDrawer` and `BlastRadiusPreview` |
| `app/lib/` | Session signing, Console API client helpers, and types |
| `Dockerfile` | Hardened `node:22-slim` non-root (`UID 1000`) `react-router-serve` container |

## Environment variables

- `CONSOLE_API_URL` — base URL of `console-api` (default `http://console-api:8082`).
- `FACTORY_API_TOKEN` — Bearer token used server-side by the BFF (never exposed to browser JS).
- `CONSOLE_SESSION_SECRET` — secret signing operator HTTP-only session cookies.
- `CONSOLE_COOKIE_SECURE` — set `true` behind TLS (`false` only for localhost HTTP).
- `TEMPORAL_UI_URL` / `EIDOS_PORTAL_URL` — optional deep links shown in navigation.
