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

    Set `POSTGRES_PASSWORD`, `DATABASE_URL`, `FACTORY_API_TOKEN`, and your GitHub/GitLab credentials in `deploy/compose/.env`.

2. Start the stack:

    ```bash
    docker compose -f deploy/compose/docker-compose.yml up --build -d
    ```

3. *(Optional)* Override `DATABASE_URL`, `TEMPORAL_ADDRESS`, and `TEMPORAL_NAMESPACE` in `.env` to point at existing external PostgreSQL or Temporal instances instead of the bundled containers.

## Notes

- `index-service` mounts `TARGET_REPO_HOST_PATH` **writable** at `/repo` because the `eidos` CLI opens `eidos/.cache/index.db` in SQLite WAL mode.
- `POST /v1/tickets` and `index-service` endpoints fail closed if `FACTORY_API_TOKEN` is unset or whitespace-only.
- See [Configuration (`factory.yaml`)](../reference/configuration.md) for provider API key references and `x-eidos` settings.
