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

    Set `POSTGRES_PASSWORD`, `DATABASE_URL`, `FACTORY_API_TOKEN`, `CONSOLE_SESSION_SECRET`, and your GitHub/GitLab credentials in `deploy/compose/.env`.

2. Start the stack:

    ```bash
    docker compose -f deploy/compose/docker-compose.yml up --build -d
    ```

    The standalone React Router Operator Console listens on `http://127.0.0.1:3000` (talking internally to `console-api` on `:8082`).

3. *(Optional)* Override `DATABASE_URL`, `TEMPORAL_ADDRESS`, and `TEMPORAL_NAMESPACE` in `.env` to point at existing external PostgreSQL or Temporal instances instead of the bundled containers.

## Notes

- The `migrate` service runs `eidos-factory db-upgrade && eidos-factory register-repo --config /config/factory.yaml`, and `intake` waits until both `migrate` completes and `temporal` passes its healthcheck.
- For local Docker sandboxes (`--runner local-docker`), run `uv run eidos-factory serve-worker --config factory.yaml --repo . --reviewer-provider openai --reviewer-model gpt-5` directly on the Docker host against this Compose stack. Use `--profile worker` when connecting a Compose worker container to a Kubernetes cluster via `--runner k8s`.
- `index-service` mounts `TARGET_REPO_HOST_PATH` **writable** at `/repo` because the `eidos` CLI opens `eidos/.cache/index.db` in SQLite WAL mode.
- `POST /v1/tickets`, `console-api`, and `index-service` endpoints fail closed if `FACTORY_API_TOKEN` is unset or whitespace-only.
- See [Operate the Factory Console](operator-console.md) and [Configuration (`factory.yaml`)](../reference/configuration.md) for console authentication and provider API key references.
