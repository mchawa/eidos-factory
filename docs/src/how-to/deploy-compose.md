# Deploy with Docker Compose

Use Docker Compose for local development or single-VPS self-hosting (`deploy/compose/`).

## Prerequisites

- Docker Engine with Compose v2
- Target repository checkout on disk (mounted into `index-service`)
- GitHub App or GitLab token and webhook secret (never committed to Git)

## Steps

1. Copy the example environment file and populate secrets:

    ```bash
    cp deploy/compose/.env.example deploy/compose/.env
    ```

    Set `POSTGRES_PASSWORD`, `DATABASE_URL`, `FACTORY_API_TOKEN`, `INDEX_READ_TOKEN`, `CONSOLE_SESSION_SECRET`, and your GitHub/GitLab credentials in `deploy/compose/.env`.

2. Start the stack:

    ```bash
    docker compose -f deploy/compose/docker-compose.yml up --build -d
    ```

    The standalone React Router Operator Console listens on `http://127.0.0.1:3000` (talking internally to `console-api` on `:8082`), and the Temporal Web UI listens on `http://127.0.0.1:8233`.

    !!! tip "Want Remote Index snapshots & embeddings without Temporal or LLM keys?"
        Use the standalone `deploy/compose/docker-compose.index.yml` stack documented in [Deploy Remote Index (Standalone)](deploy-index-standalone.md).

3. *(Optional)* Override `DATABASE_URL`, `TEMPORAL_ADDRESS`, and `TEMPORAL_NAMESPACE` in `.env` to point at existing external PostgreSQL or Temporal instances instead of the bundled containers.

## Notes

!!! warning "Upgrading PostgreSQL 16 volumes to PostgreSQL 18"
    `postgres:18-alpine` changes the default `PGDATA` layout from `/var/lib/postgresql/data` to `/var/lib/postgresql/18/docker` and mounts the volume at `/var/lib/postgresql`. Existing PostgreSQL 16 volumes cannot be booted in-place by PostgreSQL 18:

    1. Dump from the running PostgreSQL 16 stack: `docker compose -f deploy/compose/docker-compose.yml exec postgres pg_dumpall -U "${POSTGRES_USER:-eidos}" > pg16-backup.sql`
    2. Stop the stack and move or recreate the `postgres_data` volume (keep the backup until verified).
    3. Start PostgreSQL 18 (`up -d postgres`), wait until healthy, then restore: `docker compose -f deploy/compose/docker-compose.yml exec -T postgres psql -U "${POSTGRES_USER:-eidos}" -d postgres < pg16-backup.sql`
    4. Bring up the rest of the stack and confirm `eidos-factory db-upgrade` reports `head` cleanly.

- The `migrate` service runs `eidos-factory db-upgrade` (applying Alembic migrations and idempotently seeding defaults), and `intake` waits until both `migrate` completes and `temporal` passes its healthcheck.
- For local Docker sandboxes (`--runner local-docker`), run `uv run eidos-factory serve-worker --repo . --reviewer-provider openai --reviewer-model gpt-5 --index-service-url http://127.0.0.1:8081` directly on the Docker host against this Compose stack (passing `INDEX_READ_TOKEN` in the host environment so sandboxes seed read-only snapshots without receiving `FACTORY_API_TOKEN`). Use `--profile worker` when connecting a Compose worker container to a Kubernetes cluster via `--runner k8s`.
- `index-service` stays PostgreSQL-free (never receives `DATABASE_URL`), persists multi-repo snapshots, bare Git mirrors, `admin_config.json`, and Harrier ONNX model weights in named volumes `index-snapshots` (`/snapshots`) and `index-models` (`/models`), and mounts `TARGET_REPO_HOST_PATH` writable at `/repo` for local development and `compose-smoke`.
- `intake` receives `INDEX_SERVICE_URL` so verified default-branch GitHub `push` and GitLab `Push Hook` webhooks dispatch idempotent non-blocking snapshot rebuilds (`POST /v1/repos/{repo_id}/index-snapshot/rebuild`) fail-open.
- `POST /v1/tickets`, `console-api`, and `index-service` endpoints fail closed if `FACTORY_API_TOKEN` is unset or whitespace-only; `INDEX_READ_TOKEN` grants read-only snapshot, repo listing, context, blast-radius, and `/v1/embed` access while receiving HTTP `403` on `/rebuild` and `/v1/admin/config`.
- Every push and pull request on `main` runs the `compose-smoke` GitHub Actions job (`.github/workflows/ci.yml`), which builds all six per-app Dockerfiles, verifies hardened non-root execution of `worker-control` and `worker-sandbox`, boots this Compose stack against PostgreSQL 18 and Temporal, and validates `/healthz`, fail-closed auth, Alembic seeding, `index-service` queries, and Console SSR end-to-end.
- See [Deploy Remote Index (Standalone)](deploy-index-standalone.md), [Operate the Factory Console](operator-console.md), and [Configuration (PostgreSQL 18)](../reference/configuration.md) for console authentication and provider API key references.
