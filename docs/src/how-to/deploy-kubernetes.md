# Deploy on Kubernetes

Use the cloud-agnostic Kustomize manifests under [`deploy/k8s/`](https://github.com/mchawa/eidos-factory/tree/main/deploy/k8s) to run `eidos-factory` on k3s, kubeadm, GKE, EKS, or AKS.

## 1. Configure Namespace, `factory.yaml`, and Secrets

```bash
kubectl create namespace eidos-factory
kubectl create configmap eidos-factory-yaml -n eidos-factory --from-file=factory.yaml=./factory.yaml
```

- Set `REPO_CLONE_URL` in `deploy/k8s/base/configmap.yaml` for the `index-service` `clone-repo` initContainer.
- Populate and apply `deploy/k8s/base/secret.example.yaml` (never commit real secrets; prefer External Secrets or `sealed-secrets` in production).

## 2. Apply Manifests

```bash
# Base stack
kubectl apply -k deploy/k8s/base

# gVisor (runsc) RuntimeClass overlay for worker sandboxes
kubectl apply -k deploy/k8s/overlays/gvisor
```

## 3. Run Alembic PostgreSQL Migrations

Apply schema migrations once on initial deployment and on future upgrades:

```bash
DATABASE_URL="postgresql://eidos:<password>@<host>:5432/eidos_factory" \
  uv run eidos-factory db-upgrade
```

Equivalent via Alembic CLI (reads `DATABASE_URL` from the environment):

```bash
uv run alembic upgrade head
```

!!! warning "Upgrading a pre-Alembic database"
    If the database was previously initialized with raw `initdb.d`/`psql` SQL files, stamp the current revision once before running `upgrade head`:

    ```bash
    DATABASE_URL="postgresql://eidos:<password>@<host>:5432/eidos_factory" \
      uv run alembic stamp 002  # or 001 if only 001_initial_schema.sql ran
    ```

## Notes

- `index-service` uses a writable `emptyDir` at `/repo` populated by its `clone-repo` initContainer for `eidos/.cache/index.db` WAL mode.
- `docker build`, `docker compose up`, and `kubectl apply -k` require a live Docker/Kubernetes runtime; unit tests validate Python services and YAML manifests locally.
- See [Data Model (PostgreSQL)](../reference/data-model.md) for table and index details.
