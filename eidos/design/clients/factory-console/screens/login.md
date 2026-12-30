---
type: design/screen
id: SCR-LOGIN
title: "Admin Token Login"
status: active
version: "1.0.0"
route: "/login"
states:
  - name: ready
    description: "Presents admin API token sign-in form with optional sanitized return path."
  - name: invalid_credentials
    description: "Displays authentication error when upstream GET /v1/admin/overview rejects the supplied token with 401/403."
  - name: misconfigured
    description: "Fails closed when CONSOLE_SESSION_SECRET is unset or shorter than 32 characters."
---
# Screen: Admin Token Login

Unauthenticated entry route (`/login`) allowing [`PER-FACTORY-OPERATOR`](../../../../personas/factory-operator.md) to sign in with either bootstrap `ADMIN_API_TOKEN` or a DB-managed `admin` API token.

## Security Behavior
- Validates the submitted token server-side against `GET /v1/admin/overview` before sealing `{ token, actor, iat, exp }` inside a stateless HKDF-SHA256 + AES-256-GCM `HttpOnly; SameSite=Strict` cookie (`Secure` governed by `CONSOLE_COOKIE_SECURE`).
- Guards the optional `next` redirect parameter against `//` normalization bypasses after `new URL(...)`.
- Paired with `POST`-only `/logout` (`GET /logout` returns `405 Allow: POST`), clearing the cookie with `Expires=Thu, 01 Jan 1970 00:00:00 GMT` and redirecting to `/login`.
