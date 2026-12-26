# Deploy on Kubernetes

Use the cloud-agnostic Kustomize manifests under [`deploy/k8s/`](https://github.com/mchawa/eidos-factory/tree/main/deploy/k8s) to run `eidos-factory` on k3s, kubeadm, GKE, EKS, or AKS.

## 1. Configure Namespace and Secrets

```bash
kubectl create namespace eidos-factory
```

- Set `REPO_CLONE_URL` in `deploy/k8s/base/configmap.yaml` for the `index-service` `clone-repo` initContainer (the `worker` Deployment clones repositories dynamically from PostgreSQL rows per job without a static `/repo` mount).
- Populate and apply `deploy/k8s/base/secret.example.yaml` (never commit real secrets; prefer External Secrets or `sealed-secrets` in production).

## 2. Apply Manifests

```bash
# Base stack (includes migrate-job.yaml, least-privilege worker.yaml RBAC, and NetworkPolicies)
kubectl apply -k deploy/k8s/base

# gVisor (runsc) RuntimeClass overlay for worker sandboxes
kubectl apply -k deploy/k8s/overlays/gvisor
```

The bundled `eidos-factory-migrate` Job automatically runs `eidos-factory db-upgrade` (including idempotent first-boot seeding), and the `worker` Deployment runs `serve-worker --runner k8s --artifact-backend postgres` with zero `secrets` RBAC access and zero LLM API keys in its Pod environment (kubelet binds only the active provider's `secretKeyRef` inside ephemeral worker sandbox Pods).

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

- `index-service` uses a writable `emptyDir` volume at `/repo` populated by its `clone-repo` initContainer for `eidos/.cache/index.db` WAL mode; `worker` runs in dynamic multi-repo mode cloning isolated temporary workspaces per job from validated PostgreSQL `clone_url` rows.
- The worker sandbox image (`apps/worker/Dockerfile.sandbox`) installs `uv`, `eidos-ai==1.2.0`, `orjson==3.13.0`, checksum-verified `goose` (`v1.64.0`) and `opencode` (`v2.6.7`), the standalone ACP runner shim at `/opt/eidos/bin/eidos_acp_runner.py`, and vendored `.agents/skills` under `/opt/eidos/` so writable `/home/worker` `emptyDir` mounts never shadow installed binaries or skills; each control-plane service image (`apps/{intake,index-service,console-api,worker}/Dockerfile`) installs only Python, its workspace package closure, and `eidos-ai==1.2.0` (zero coding-agent harness binaries or skills).
- The base Kustomize stack includes separate multi-replica `console-api` (`:8082`, `replicas: 2` with `RollingUpdate`, PostgreSQL circuit-breaker persistence, and `LISTEN/NOTIFY` SSE fan-out) and `console` React Router SSR (`:3000`) deployments with least-privilege `NetworkPolicy` isolation (`console-api` accepts ingress only from `console`; `console` never mounts `DATABASE_URL` or forge tokens). Expose `console` behind your ingress controller or OAuth2 Proxy (`CONSOLE_TRUSTED_USER_HEADER` + `CONSOLE_TRUSTED_PROXY_SECRET`).
- Pushing a semver Git tag (`v*.*.*`) triggers `.github/workflows/release.yml`, which builds and publishes multi-arch (`linux/amd64`, `linux/arm64`) images for all six services (`intake`, `index-service`, `console-api`, `worker-control`, `worker`, `console`) to `ghcr.io/mchawa/eidos-factory/*` with SPDX SBOMs and SLSA build-provenance attestations; manual `workflow_dispatch` runs default to dry-run builds (`push_images: false`). GitHub Actions also verifies PostgreSQL 18 migrations/queries and builds + smoke-tests all six Dockerfiles and the Docker Compose stack live on every `main` push and pull request (`kubectl apply -k` itself requires a target Kubernetes cluster).
- See [Operate the Factory Console](operator-console.md) and [Data Model (PostgreSQL)](../reference/data-model.md) for console controls and table details.
