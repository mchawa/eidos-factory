# `web-console` How-to guides

## Run in development mode

Copy `config/.env.example` or export the required variables directly:

```bash
cd apps/web-console
cp config/.env.example .env
export API_INDEX_URL="http://127.0.0.1:8081"
export CONSOLE_SESSION_SECRET="replace-with-a-random-secret-at-least-32-chars"
export CONSOLE_COOKIE_SECURE="false"
pnpm run dev
```

Sign in at `http://localhost:5173/login` with your bootstrap `ADMIN_API_TOKEN` or a DB-managed `admin` API token.

## Verify types, unit tests, and production SSR build

```bash
cd apps/web-console
pnpm install
pnpm run typecheck
pnpm run test
pnpm run build
```
