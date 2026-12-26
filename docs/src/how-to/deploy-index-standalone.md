# Deploy Remote Index (Standalone)

Run `eidos-factory` in **Remote Index Only** mode (`deployment_mode: "index_only"`) to build centralized, read-only Eidos SQLite index snapshots (`eidos/.cache/index.db`) and host warm Harrier ONNX spec embeddings (`POST /v1/embed`) across multiple repositories — with **zero Temporal, zero coding-agent workers, and zero LLM API keys**.

## What Runs in Remote Index Only Mode

| Service | Port | Role |
| :--- | :--- | :--- |
| `postgres` | `5432` | PostgreSQL 18 configuration store (`factory_settings`, `repos`, `audit_events`) — never accessed by `index-service`. |
| `migrate` | — | One-shot `eidos-factory db-upgrade` job applying migrations `0001`–`0006` and idempotently seeding defaults. |
| `index-service` | `8081` | DB-free multi-repo snapshot builder/server, warm Harrier ONNX `/v1/embed` worker (via isolated `/opt/eidos`), direct GitHub/GitLab push webhook receiver, and optional `git ls-remote` poller. |
| `console-api` | `8082` | Operator Console Ops API running with `--mode index-only` (`FACTORY_DEPLOYMENT_MODE=index_only`), skipping Temporal and pushing sanitized config (`PUT /v1/admin/config`) to `index-service`. |
| `console` | `3000` | React Router SSR Operator Console with `/setup` mode selection and `/index` (`SCR-REMOTE-INDEX`) multi-repo snapshot management & copyable developer CLI snippets. |

## Split-Token Security (`DEC-INDEX-SPLIT-READ-TOKEN`)

`index-service` enforces strict separation between administrative control and developer/sandbox read access:

- **`FACTORY_API_TOKEN` (admin only)**: Kept strictly inside the control plane (`console-api`, `console`, `intake`, and `index-service`). Grants `PUT/GET /v1/admin/config`, `POST /v1/repos/{repo_id}/index-snapshot/rebuild`, and all read routes. **Never** distribute `FACTORY_API_TOKEN` to developer laptops or worker sandboxes.
- **`INDEX_READ_TOKEN` (read-only)**: Stored in a dedicated non-control Secret (`eidos-factory-index-read-secrets` on Kubernetes) and shared with developer workstations as `EIDOS_INDEX_REMOTE_TOKEN`. Grants `GET /v1/repos`, `GET /v1/repos/{repo_id}/index-snapshot`, `POST /v1/embed`, `POST /v1/context`, and `POST /v1/blast-radius`, and is rejected with **HTTP `403`** on `/rebuild` and `/v1/admin/config`.
- **Zero snapshot writeback & zero raw secrets**: Snapshots are strictly read-only (`GET` only; no upload/PUT/DELETE endpoints exist). PostgreSQL and `<snapshot_dir>/admin_config.json` store environment variable names (`token_env`, `webhook_secret_env`) only — never raw Git tokens or webhook secrets.
- **DB-free `index-service` (`DEC-INDEX-DB-FREE-ADMIN-PUSH`)**: `index-service` never receives `DATABASE_URL` and is blocked from PostgreSQL TCP `5432` by Kubernetes `NetworkPolicy`.

## Option 1: Docker Compose (Standalone Stack)

Use `deploy/compose/docker-compose.index.yml`, which excludes `temporal`, `temporal-ui`, `intake`, and `worker` completely:

1. Copy the standalone environment template and populate secrets:

    ```bash
    cp deploy/compose/.env.index.example deploy/compose/.env.index
    ```

    Set `POSTGRES_PASSWORD`, `DATABASE_URL`, `FACTORY_API_TOKEN`, `INDEX_READ_TOKEN`, `CONSOLE_SESSION_SECRET`, and any optional private-repo `GITHUB_TOKEN`/`GITLAB_TOKEN` or direct push webhook secrets (`GITHUB_WEBHOOK_SECRET`/`GITLAB_WEBHOOK_TOKEN`). No LLM API keys are needed.

2. Start the standalone stack:

    ```bash
    docker compose --env-file deploy/compose/.env.index \
      -f deploy/compose/docker-compose.index.yml up --build -d
    ```

    Persistent named volumes `index-snapshots` (`/snapshots`) and `index-models` (`/models`) retain built snapshots, bare Git mirrors, `admin_config.json`, and Harrier ONNX weights across restarts.

3. Open the Operator Console at `http://127.0.0.1:3000`, sign in with `FACTORY_API_TOKEN`, select **Remote Index Only** on `/setup` (no LLM provider or model required), add your repositories, and manage snapshots from `/index` (**Rebuild Now**, **Sync Now**, global/per-repo `enable_embeddings`, `history_depth`, `max_snapshots`, `poll_interval_seconds`).

## Option 2: Kubernetes (`deploy/k8s/overlays/index-only/`)

Use the dedicated Kustomize overlay under `deploy/k8s/overlays/index-only/`, which deploys `namespace`, `configmap`, `postgres`, `migrate`, `index-service`, `console-api` (`--mode index-only` + `FACTORY_DEPLOYMENT_MODE=index_only`), `console`, and scoped `NetworkPolicy` manifests while deleting `temporal`, `intake`, `worker`, and `worker-sandbox`:

1. Create the namespace and apply your Secrets (never commit real credentials):

    ```bash
    kubectl create namespace eidos-factory
    # Populate and apply eidos-factory-control-secrets (no LLM keys needed)
    # and the dedicated non-control eidos-factory-index-read-secrets Secret:
    kubectl apply -f deploy/k8s/base/secret.example.yaml  # after replacing placeholders via ESO/sealed-secrets
    ```

2. Apply the Remote Index Only overlay:

    ```bash
    kubectl apply -k deploy/k8s/overlays/index-only
    ```

3. Storage and scheduling layout (single-writer RWO PVC):
    - `index-service` runs `replicas: 1` with `strategy.type: Recreate` and `resources.limits.memory: 2Gi` (request `500m` CPU / `512Mi` memory).
    - A single `ReadWriteOnce` PersistentVolumeClaim (`index-service-data`, `10Gi`) mounts at `/snapshots` (`subPath: snapshots`) and `/models` (`subPath: models`).
    - All `emptyDir` scratch mounts (`/tmp`, `/home/factory`) declare explicit `sizeLimit` caps with `readOnlyRootFilesystem: true` and `runAsUser: 1000`.
    - `index-service-egress` allows only DNS (`53`/`5353`) and outbound HTTPS (`443`) for Git mirror cloning and optional Harrier ONNX model downloads (PostgreSQL `5432` remains strictly blocked).
    - To serve developer laptops (`GET /v1/repos*`, `POST /v1/embed`) or inbound GitHub/GitLab push webhooks (`POST /webhooks/{github,gitlab}`) from outside the cluster, add an Ingress/Gateway route to `index-service:8081` and extend `index-service-ingress` with your ingress controller namespace/pod selector.

## Option 3: Headless Mode (Zero PostgreSQL, Zero UI)

For CI pipelines or minimal single-container deployments without PostgreSQL or the Operator Console, run `serve-index` directly with a YAML or JSON `--repos-config` file:

```yaml
# repos.yaml — env-var names only (never embed raw tokens or secrets)
enable_embeddings: true
history_depth: 500
max_snapshots: 5
poll_interval_seconds: 300
repos:
  - repo_id: 1
    slug: acme/payments-api
    forge: github
    default_branch: main
    clone_url: https://github.com/acme/payments-api.git
    token_env: GITHUB_TOKEN
    webhook_secret_env: GITHUB_WEBHOOK_SECRET
    index_enabled: true
  - repo_id: 2
    slug: acme/ledger-core
    forge: gitlab
    default_branch: main
    clone_url: https://gitlab.com/acme/ledger-core.git
    token_env: GITLAB_TOKEN
    webhook_secret_env: GITLAB_WEBHOOK_TOKEN
    history_depth: 1000
    max_snapshots: 10
```

```bash
export FACTORY_API_TOKEN="replace-with-random-bearer-token"
export INDEX_READ_TOKEN="replace-with-random-readonly-index-token"
export GITHUB_TOKEN="..."
export GITHUB_WEBHOOK_SECRET="..."

eidos-factory serve-index \
  --repos-config repos.yaml \
  --snapshot-dir /snapshots \
  --model-dir /models \
  --api-token-env FACTORY_API_TOKEN \
  --read-token-env INDEX_READ_TOKEN \
  --host 0.0.0.0 \
  --port 8081
```

To build a single verified compressed snapshot offline (for example inside a release CI job):

```bash
eidos-factory build-index-snapshot \
  --repo . \
  --repo-id 1 \
  --repo-slug acme/payments-api \
  --snapshot-dir /snapshots \
  --model-dir /models \
  --enable-embeddings \
  --json
```

## Triggering Automatic Snapshot Rebuilds

`index-service` supports three rebuild triggers:

1. **Direct GitHub / GitLab push webhooks on `index-service` (`:8081`)** — ideal for standalone Remote Index Only mode (no `intake` service required):
    - GitHub: configure a repository webhook for **Push events** targeting `https://<index-host>/webhooks/github` with the secret referenced by `webhook_secret_env` (`X-Hub-Signature-256`, `X-GitHub-Event: push`).
    - GitLab: configure a **Push events** webhook targeting `https://<index-host>/webhooks/gitlab` with the token referenced by `webhook_secret_env` (`X-Gitlab-Token`, `X-Gitlab-Event: Push Hook`).
    - Non-default branches, tag pushes (`refs/tags/*`), and branch deletions (all-zero SHA) are ignored (`200`); verified default-branch pushes enqueue an idempotent bounded rebuild (`202`).
2. **Optional background Git polling** — set `poll_interval_seconds` (via `/index` UI, `repos.yaml`, or `--poll-interval-seconds 300`) to run `git ls-remote` periodically when inbound webhooks cannot reach your network.
3. **Manual or CI rebuilds** — click **Rebuild Now** in `/index` or call `POST /v1/repos/{repo_id}/index-snapshot/rebuild` with `Authorization: Bearer $FACTORY_API_TOKEN`.

## Developer Workstation Setup (`eidos/eidos.yaml` + `eidos index pull`)

In each target repository, commit the non-secret remote URL in `eidos/eidos.yaml` (copyable per repository directly from `/index` in the Operator Console):

```yaml
version: 1
context:
  index:
    remote_url: "https://index.factory.example.com"
    repo_id: 1          # optional; auto-resolved via GET /v1/repos from git remote origin
    auto_seed: true     # fail-open cold auto-seed when eidos/.cache/index.db is missing
  semantic:
    remote_embed_url: "https://index.factory.example.com/v1/embed"
    remote_embed_docs: false  # default query-only; set true for bounded inline doc refresh
```

Keep the read-only token strictly in your shell environment (never committed to `eidos/eidos.yaml`):

```bash
export EIDOS_INDEX_REMOTE_TOKEN="<INDEX_READ_TOKEN>"

# Pull and verify the latest canonical snapshot (wire + uncompressed SHA-256, SQLite trusted_schema=OFF)
eidos index pull --json

# Inspect local seeded index health and query immediately
eidos index status --json
```

When `index-service` is unreachable or embeddings are disabled (`503`), `eidos` fails open cleanly and falls back to local incremental indexing and FTS5 BM25 search without blocking developer workflows.
