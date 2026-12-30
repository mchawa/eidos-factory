# `web-console` Explanation

## Direct `api-index` architecture & AEAD session isolation

Server environment settings are centralized in `app/config/env.server.ts` (documented in `config/.env.example`), failing closed on startup and on every request if `CONSOLE_SESSION_SECRET` is missing or shorter than 32 characters, or if `API_INDEX_URL` / `PORT` are invalid.

The Web Console communicates directly with `api-index` `/v1/admin/*` over the internal cluster network without a separate BFF hop, database connection, or Git/Forge credentials. When an operator signs in at `/login`, the server verifies their `ADMIN_API_TOKEN` or DB `admin` API token against `GET /v1/admin/overview` and seals `{ token, actor, iat, exp }` inside a stateless AEAD-encrypted cookie (HKDF-SHA256 key derivation + AES-256-GCM with fresh 16-byte salt, fresh 12-byte IV, authenticated `exp`, and `HttpOnly; SameSite=Strict`).

- Admin bearer tokens are never embedded in plaintext in cookies, HTML, JSON loader payloads, or browser JavaScript (`INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK`).
- `/logout` is strictly `POST`-only and clears the session cookie with `Expires=Thu, 01 Jan 1970 00:00:00 GMT`.
- Any upstream `401` or `403` from `/v1/admin/*` immediately clears the session cookie and redirects to `/login`.

## Zero LLM or ML SDKs

`apps/web-console/package.json` contains zero LLM or ML/ONNX SDK dependencies, enforced continuously by `POL-ZERO-LLM-SDKS`.
