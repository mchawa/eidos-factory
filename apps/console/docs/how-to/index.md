# `console` How-to guides

## Run in development mode

```bash
cd apps/console
export CONSOLE_API_URL="http://127.0.0.1:8082"
export FACTORY_API_TOKEN="replace-with-random-token"
export CONSOLE_SESSION_SECRET="replace-with-32-byte-secret"
pnpm run dev
```

## Verify types, unit tests, and production SSR build

```bash
cd apps/console
pnpm run typecheck
pnpm run test
pnpm run build
```
