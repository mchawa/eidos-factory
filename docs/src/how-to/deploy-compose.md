# Deploy with Docker Compose

Run `eidos-factory` locally or on a single VPS using two cleanly separated Compose stacks connected by the shared `eidos-factory` Docker network:

- **Infrastructure (`deploy/compose/docker-compose.infra.yml` + `.env.infra.example`)** — stateful backing stores (`postgres` and `rustfs`).
- **Applications (`deploy/compose/docker-compose.apps.yml` + `.env.apps.example`)** — stateless application services (`migrate-api-index`, `migrate-worker-indexer`, `api-index`, `svc-embed`, `worker-indexer`, and `web-console`) plus the optional one-shot `model-seed` profile (`--profile model-seed`).

For running a single service directly on your host during development, each service also maintains its own environment template at `apps/<service>/config/.env.example`.

## Services Included

### Infrastructure Stack (`docker-compose.infra.yml`)

| Service | Port (loopback) | Role |
| :--- | :--- | :--- |
| `postgres` | internal `:5432` | Hardened PostgreSQL 18 (`postgres:18-alpine`, UID `70:70`, `read_only: true`, bounded `tmpfs`, `mem_limit: 2g`, `/var/lib/postgresql`) |
| `rustfs` | `127.0.0.1:9000`, `127.0.0.1:9001` | Apache-2.0 S3-compatible object storage (`rustfs/rustfs:1.1.0`, UID `10001:10001`, `read_only: true`, `mem_limit: 2g`) |

### Application Stack (`docker-compose.apps.yml`)

| Service | Port (loopback) | Role |
| :--- | :--- | :--- |
| `migrate-api-index` | one-shot | Runs `/app/apps/api-index/scripts/migrate.sh` (retries PostgreSQL, runs `python -m api_index.db.migrate`, seeds `server_settings`, and ensures `S3_BUCKET` exists) |
| `migrate-worker-indexer` | one-shot | Runs `/app/apps/worker-indexer/scripts/migrate.sh` (retries PostgreSQL and runs `python -m worker_indexer.db.migrate`) |
| `api-index` | `127.0.0.1:8081` | Stateless client, webhook, embed-proxy, and `/v1/admin/*` HTTP API |
| `svc-embed` | `127.0.0.1:8082` | DB-free warm embedding service (default `EMBED_BACKEND=harrier` ONNX pool with `/models` volume & `HF_HUB_OFFLINE=1`; or `EMBED_BACKEND=openai_compat` HTTP upstream) |
| `model-seed` | optional profile (`model-seed`) | One-shot CPU/ONNX seeder (`python -m svc_embed.services.model_seed`, disk-backed `embed_seed_staging:/staging` volume) uploading pinned Harrier artifacts + `model-manifest.json` last into RustFS/S3 (`harrier` mode only; not needed for `openai_compat`) |
| `worker-indexer` | `127.0.0.1:8083` | Stateless Git + Eidos incremental snapshot builder, poller, org/group auto-discovery, and GC |
| `web-console` | `127.0.0.1:3000` | React Router v8 SSR Operator Web Console |

## 1. Start Infrastructure (`infra.yml`)

```bash
cp deploy/compose/.env.infra.example deploy/compose/.env.infra
# Replace POSTGRES_PASSWORD, RUSTFS_ACCESS_KEY, and RUSTFS_SECRET_KEY in .env.infra
docker compose --env-file deploy/compose/.env.infra \
  -f deploy/compose/docker-compose.infra.yml up -d
```

## 2. Configure & Start Applications (`apps.yml`)

```bash
cp deploy/compose/.env.apps.example deploy/compose/.env.apps
```

Replace every placeholder secret in `deploy/compose/.env.apps`:

- `DATABASE_URL` (matching `POSTGRES_PASSWORD` in `.env.infra` or your external PostgreSQL 18)
- `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY` (matching `RUSTFS_ACCESS_KEY` / `RUSTFS_SECRET_KEY` or your external S3)
- `ADMIN_API_TOKEN` (bootstrap admin token for `/v1/admin/*` and initial Web Console login)
- `EMBED_INTERNAL_TOKEN` (shared secret between `api-index`, `worker-indexer`, and `svc-embed`)
- `CONSOLE_SESSION_SECRET` (minimum 32 random characters; `web-console` fails closed if shorter)
- Optional `GITHUB_TOKEN` / `GITLAB_TOKEN` (Forge PATs for cloning & org/group auto-discovery, mounted **only** into `worker-indexer`)
- Optional `GITHUB_WEBHOOK_SECRET` / `GITLAB_WEBHOOK_TOKEN` (mounted strictly into `api-index` for webhook verification — never mounted on `worker-indexer`)
- Optional `S3_AUTO_CREATE_BUCKET` (`true` default for local RustFS; set `false` for pre-provisioned least-privilege external S3 buckets), `DB_POOL_*`, `S3_TIMEOUT_SECONDS`, `S3_SESSION_TOKEN`, `API_INDEX_TRUST_PROXY_HEADERS`, `CONSOLE_TRUST_PROXY_HEADERS`, `EMBED_ONNX_INTRA_OP_THREADS`, and `INDEXER_DISCOVERY_*` / `*_ALLOW_PRIVATE_CLONE_HOSTS` tuning

Launch the application services:

```bash
docker compose --env-file deploy/compose/.env.apps \
  -f deploy/compose/docker-compose.apps.yml up --build -d
```

## Alternative: Combined Single-Command Launch

To boot both stacks together in one command (for example in CI or ephemeral environments):

```bash
cat deploy/compose/.env.infra deploy/compose/.env.apps > deploy/compose/.env
docker compose --env-file deploy/compose/.env \
  -f deploy/compose/docker-compose.infra.yml \
  -f deploy/compose/docker-compose.apps.yml up --build -d
```

`migrate-api-index` (`/app/apps/api-index/scripts/migrate.sh`) and `migrate-worker-indexer` (`/app/apps/worker-indexer/scripts/migrate.sh`) retry briefly until PostgreSQL 18 and RustFS accept connections, run independently in any order against their isolated Alembic version tables, and exit `0` before `api-index` and `worker-indexer` start. All services enforce `read_only: true`, `cap_drop: ["ALL"]`, `no-new-privileges:true`, explicit `mem_limit` bounds, bounded `tmpfs` (including `5 GiB` `/work` on `worker-indexer`), and container `healthcheck` probes (using Python `urllib` / Node `fetch`).

`.env.apps.example` pre-configures `EMBED_MODEL_S3_PREFIX=models/harrier-oss-v1-0.6b/quantized` with `HF_HUB_OFFLINE=1`, so `svc-embed` stays cleanly in `awaiting_seed` (`503` on `/readyz`, zero worker respawn churn) until Harrier weights are seeded into RustFS (and warms automatically once seeding finishes; clear `EMBED_MODEL_S3_PREFIX=` only if using a pre-mounted `/models` volume, or switch to `EMBED_BACKEND=openai_compat` / `EMBED_ENABLED=false`).

To seed Harrier ONNX weights into RustFS once so `svc-embed` boots air-gapped (`HF_HUB_OFFLINE=1`):

```bash
docker compose --env-file deploy/compose/.env.apps \
  -f deploy/compose/docker-compose.apps.yml \
  --profile model-seed run --rm model-seed
```

Extra flags (such as `--force`) can be appended directly after `model-seed`. To import from a pre-staged offline host directory instead of downloading directly over HTTPS, bind-mount it read-only at `/import:ro` (avoiding collision with the `embed_seed_staging:/staging` volume) and pass `--local-dir /import`:

```bash
docker compose --env-file deploy/compose/.env.apps \
  -f deploy/compose/docker-compose.apps.yml \
  --profile model-seed run --rm \
  -v /path/to/harrier-model:/import:ro \
  model-seed --local-dir /import
```

## 3. Verify Health & Endpoints

```bash
curl -fsS http://127.0.0.1:8081/readyz
curl -fsS http://127.0.0.1:8082/healthz
curl -fsS http://127.0.0.1:8083/readyz
curl -fsS http://127.0.0.1:3000/healthz
```

Once `model-seed` finishes (or when using `EMBED_BACKEND=openai_compat` or `EMBED_ENABLED=false`), verify `svc-embed` readiness too:

```bash
curl -fsS http://127.0.0.1:8082/readyz
```

- Open the Web Console at `http://127.0.0.1:3000/login` and sign in with `ADMIN_API_TOKEN`.
- Inspect buckets and snapshots in the RustFS Console at `http://127.0.0.1:9001/rustfs/console/`.
- Scrape Prometheus metrics from `:8081/metrics`, `:8082/metrics`, and `:8083/metrics`.

## Using an OpenAI-Compatible Embedding Backend (`EMBED_BACKEND=openai_compat`)

`docker-compose.apps.yml` defaults `EMBED_BACKEND` to `harrier` (preserving air-gapped local Harrier ONNX behavior when no upstream variables are set) and passes through all optional `EMBED_UPSTREAM_*` and `EMBED_*_PREFIX` variables strictly to `svc-embed` (never to `api-index`, `worker-indexer`, `web-console`, or `model-seed`).

When `EMBED_BACKEND=openai_compat` is configured in `deploy/compose/.env.apps`, **skip the `model-seed` profile completely**—`svc-embed` bypasses RustFS/S3 model sync and local ONNX initialization automatically (RustFS/S3 is still used by `api-index` and `worker-indexer` for snapshots and portals).

Add one of the following blocks to `deploy/compose/.env.apps`, then run `docker compose --env-file deploy/compose/.env.apps -f deploy/compose/docker-compose.apps.yml up -d`:

=== "OpenAI"

    ```env
    EMBED_BACKEND=openai_compat
    EMBED_UPSTREAM_URL=https://api.openai.com/v1/embeddings
    EMBED_UPSTREAM_MODEL=text-embedding-3-small
    EMBED_UPSTREAM_API_KEY=replace-with-openai-api-key
    EMBED_UPSTREAM_DIMENSIONS=1024
    EMBED_UPSTREAM_ENCODING_FORMAT=base64
    EMBED_UPSTREAM_MAX_CONCURRENCY=4
    ```

=== "Azure OpenAI"

    ```env
    EMBED_BACKEND=openai_compat
    EMBED_UPSTREAM_URL=https://<resource>.openai.azure.com/openai/deployments/<deployment>/embeddings?api-version=2024-02-01
    EMBED_UPSTREAM_MODEL=<deployment>
    EMBED_UPSTREAM_API_KEY=replace-with-azure-api-key
    EMBED_UPSTREAM_API_KEY_HEADER=api-key
    EMBED_UPSTREAM_DIMENSIONS=1024
    ```

=== "Gemini (OpenAI-compat)"

    ```env
    EMBED_BACKEND=openai_compat
    EMBED_UPSTREAM_URL=https://generativelanguage.googleapis.com/v1beta/openai/embeddings
    EMBED_UPSTREAM_MODEL=gemini-embedding-001
    EMBED_UPSTREAM_API_KEY=replace-with-gemini-api-key
    EMBED_UPSTREAM_DIMENSIONS=1024
    ```

=== "Ollama / vLLM / TEI"

    ```env
    EMBED_BACKEND=openai_compat
    # Point at a service on the eidos-factory network (or host.docker.internal)
    EMBED_UPSTREAM_URL=http://ollama:11434/v1/embeddings
    EMBED_UPSTREAM_MODEL=bge-m3
    EMBED_UPSTREAM_API_KEY=
    EMBED_UPSTREAM_ENCODING_FORMAT=none
    # Trailing spaces are preserved verbatim by svc-embed
    EMBED_QUERY_PREFIX="query: "
    EMBED_DOC_PREFIX="passage: "
    ```

Verify `svc-embed` reports `"backend": "openai_compat"` and `"ready": true`:

```bash
curl -fsS http://127.0.0.1:8082/readyz
```

## Using External PostgreSQL or External S3

Because `docker-compose.apps.yml` declares **zero** `depends_on` links to `postgres` or `rustfs`, you can skip `docker-compose.infra.yml` completely:

1. Point `DATABASE_URL` and `S3_*` in `deploy/compose/.env.apps` to your managed PostgreSQL 18 and AWS S3 / GCS / Cloudflare R2 / standalone RustFS endpoints.
2. Run `docker compose --env-file deploy/compose/.env.apps -f deploy/compose/docker-compose.apps.yml up --build -d`.

## Presigned Redirects in Local Compose

When enabling **Presigned Redirects** (`presigned_redirect_enabled=true`) in `/settings`, ensure `S3_PUBLIC_ENDPOINT_URL` points to the host/URL reachable by developer clients (for local testing: `http://127.0.0.1:9000`, pre-configured in `.env.apps.example`).
