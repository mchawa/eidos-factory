# Deploy on Kubernetes

Use the cloud-agnostic Kustomize manifests under [`deploy/k8s/`](https://github.com/mchawa/eidos-factory/tree/main/deploy/k8s) to run `eidos-factory` on k3s, kubeadm, GKE, EKS, or AKS.

## 1. Configure Namespace and Secrets

```bash
kubectl create namespace eidos-factory
```

- Populate and apply `deploy/k8s/base/secret.example.yaml` (never commit real secrets; prefer External Secrets or `sealed-secrets` in production). This defines three isolated Secrets: `eidos-factory-control-secrets` (control plane only), `eidos-factory-worker-secrets` (LLM API keys for worker sandboxes), and `eidos-factory-index-read-secrets` (dedicated non-control `INDEX_READ_TOKEN` for read-only snapshot pulls and `/v1/embed`).
- Review `deploy/k8s/base/configmap.yaml` (`INDEX_SERVICE_URL` defaults to `http://index-service.eidos-factory.svc.cluster.local:8081`). Repositories are managed dynamically from PostgreSQL via the Operator Console (`console-api` pushes sanitized config to `index-service` via `PUT /v1/admin/config`, and `worker` clones repositories dynamically per job).

## 2. Apply Manifests

```bash
# Base full-factory stack (includes migrate-job.yaml, least-privilege worker.yaml RBAC, and NetworkPolicies)
kubectl apply -k deploy/k8s/base

# gVisor (runsc) RuntimeClass overlay for worker sandboxes
kubectl apply -k deploy/k8s/overlays/gvisor

# Standalone Remote Index Only overlay (zero Temporal, intake, or worker workloads)
kubectl apply -k deploy/k8s/overlays/index-only
```

The bundled `eidos-factory-migrate` Job automatically runs `eidos-factory db-upgrade` (including idempotent first-boot seeding), and the `worker` Deployment runs `serve-worker --runner k8s --artifact-backend postgres --k8s-index-read-secret eidos-factory-index-read-secrets` with zero `secrets` RBAC access and zero LLM API keys in its Pod environment (kubelet binds only the active provider's `secretKeyRef` and optional read-only `INDEX_READ_TOKEN` inside ephemeral worker sandbox Pods).

## 3. Run Alembic PostgreSQL Migrations Manually (Optional)

You can also apply schema migrations and seed first-boot defaults directly from a workstation:

```bash
DATABASE_URL="postgresql://eidos:<password>@<host>:5432/eidos_factory" \
  uv run eidos-factory db-upgrade
```

Equivalent via Alembic CLI (reads `DATABASE_URL` from the environment):

```bash
uv run alembic -c packages/factory-core/alembic.ini upgrade head
```

!!! warning "Upgrading a pre-Alembic or PostgreSQL 16 database"
    If the database was previously initialized with raw `initdb.d`/`psql` SQL files, stamp the current revision once before running `upgrade head`:

    ```bash
    DATABASE_URL="postgresql://eidos:<password>@<host>:5432/eidos_factory" \
      uv run alembic -c packages/factory-core/alembic.ini stamp 0002  # or 0001 if only 001_initial_schema.sql ran
    ```

    When upgrading an existing PostgreSQL 16 PVC to `postgres:18-alpine` (which moves `PGDATA` to `/var/lib/postgresql/18/docker` and mounts the PVC at `/var/lib/postgresql`), dump with `pg_dumpall` from PostgreSQL 16, provision a fresh PVC (or clean volume) for PostgreSQL 18, and restore the dump before running `eidos-factory db-upgrade`.

## Notes

- `index-service` runs with `replicas: 1`, `strategy.type: Recreate`, `limits.memory: 2Gi`, and a single `ReadWriteOnce` PersistentVolumeClaim (`index-service-data`, `10Gi`) mounted at `/snapshots` (`subPath: snapshots`) and `/models` (`subPath: models`), with `sizeLimit` bounds on scratch `emptyDir` mounts (`/tmp`, `/home/factory`). It never receives `DATABASE_URL` and is blocked from PostgreSQL TCP `5432` by `index-service-egress`.
- `worker-sandbox-egress` allows ephemeral sandboxes to reach `index-service` on TCP `8081` only (for read-only snapshot seeding and `/v1/embed` with `eidos-factory-index-read-secrets`), while keeping PostgreSQL (`5432`), Temporal (`7233`), `intake` (`8080`), and `console-api` (`8082`) strictly blocked. `KubernetesSandboxRunner` excludes `eidos/.cache` and `eidos/.cache/**` from patch extraction.
- The worker sandbox image (`apps/worker/Dockerfile.sandbox`) installs `uv`, `eidos-ai==1.4.0`, `orjson==3.13.0`, checksum-verified `goose` (`v1.64.0`) and `opencode` (`v2.6.7`), the standalone ACP runner shim at `/opt/eidos/bin/eidos_acp_runner.py`, and vendored `.agents/skills` under `/opt/eidos/` so writable `/home/worker` `emptyDir` mounts never shadow installed binaries or skills. `apps/index-service/Dockerfile` installs `"eidos-ai[semantic]==1.4.0"` solely inside `/opt/eidos` to run the isolated stdio Harrier ONNX embedding worker without adding ML SDKs to `uv.lock`; the other control-plane images (`intake`, `console-api`, `worker-control`) install `eidos-ai==1.4.0` with zero coding-agent harness binaries.
- The base Kustomize stack includes separate multi-replica `console-api` (`:8082`, `replicas: 2` with `RollingUpdate`, PostgreSQL circuit-breaker persistence, and `LISTEN/NOTIFY` SSE fan-out) and `console` React Router SSR (`:3000`) deployments with least-privilege `NetworkPolicy` isolation (`console-api` accepts ingress only from `console`; `console` never mounts `DATABASE_URL` or forge tokens). Expose `console` behind your ingress controller or OAuth2 Proxy (`CONSOLE_TRUSTED_USER_HEADER` + `CONSOLE_TRUSTED_PROXY_SECRET`).
- Pushing a semver Git tag (`v*.*.*`) triggers `.github/workflows/release.yml`, which builds and publishes multi-arch (`linux/amd64`, `linux/arm64`) images for all six services (`intake`, `index-service`, `console-api`, `worker-control`, `worker`, `console`) to `ghcr.io/mchawa/eidos-factory/*` with SPDX SBOMs and SLSA build-provenance attestations; manual `workflow_dispatch` runs default to dry-run builds (`push_images: false`). GitHub Actions also verifies PostgreSQL 18 migrations/queries and builds + smoke-tests all six Dockerfiles and the Docker Compose stack live on every `main` push and pull request (`kubectl apply -k` itself requires a target Kubernetes cluster).
- See [Deploy Remote Index (Standalone)](deploy-index-standalone.md), [Operate the Factory Console](operator-console.md), and [Data Model (PostgreSQL)](../reference/data-model.md) for standalone Remote Index mode, console controls, and table details.
