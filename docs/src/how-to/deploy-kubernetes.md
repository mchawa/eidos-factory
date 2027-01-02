# Deploy on Kubernetes

`deploy/k8s/` provides cloud-agnostic Kustomize manifests hardened for production multi-replica deployments across any CNCF-conformant Kubernetes cluster (EKS, GKE, AKS, k3s, or bare-metal).

## Manifest Overview

- **`deploy/k8s/base/`**:
  - `namespace.yaml` — `eidos-factory` namespace.
  - `configmap.yaml` — non-secret configuration (`S3_*`, `API_INDEX_URL`, `EMBED_*`, `INDEXER_*`).
  - `secret.example.yaml` — **6 least-privilege Secrets** partitioned by trust boundary (`db`, `storage`, `api`, `embed`, `indexer`, `console`), plus optional `eidos-factory-github-app-secrets` mounted read-only into `worker-indexer` only. Intentionally omitted from `kustomization.yaml`.
  - `postgres.yaml` — PostgreSQL 18 `StatefulSet` (UID/GID/fsGroup `70`, `PGDATA=/var/lib/postgresql/18/docker`, 20Gi PVC).
  - `rustfs.yaml` — Apache-2.0 RustFS `StatefulSet` (UID/GID/fsGroup `10001`, ports `9000`/`9001`, 50Gi PVC).
  - `migrate-job.yaml` — two independent per-service `Job`s: `eidos-factory-migrate-api-index` (`/app/apps/api-index/scripts/migrate.sh`: `python -m api_index.db.migrate` + idempotent S3 bucket initialization) and `eidos-factory-migrate-worker-indexer` (`/app/apps/worker-indexer/scripts/migrate.sh`: `python -m worker_indexer.db.migrate`).
  - `model-seed-job.yaml` — one-shot idempotent CPU/ONNX `Job` (`eidos-factory-model-seed`, running `python -m svc_embed.services.model_seed`) that downloads pinned Harrier ONNX weights via `/opt/eidos` (`eidos index semantic setup`), uploads payload artifacts first, and publishes `model-manifest.json` last into RustFS/S3.
  - `api-index.yaml` — `Service` (`:8081`), `Deployment` (`replicas: 2`), `HPA` (`2..10`), `PDB` (`minAvailable: 1`).
  - `svc-embed.yaml` — `Service` (`:8082`), `Deployment` (`replicas: 2`, **zero `DATABASE_URL`**, `HF_HUB_OFFLINE=1`), `HPA` (`2..8`), `PDB` (`minAvailable: 1`).
  - `worker-indexer.yaml` — `Service` (`:8083`), `Deployment` (`replicas: 2`), `HPA` (`2..10`), `PDB` (`minAvailable: 1`).
  - `web-console.yaml` — `Service` (`:3000`), `Deployment` (`replicas: 2`, **zero `DATABASE_URL`**), `PDB` (`minAvailable: 1`).
  - `networkpolicy.yaml` — strict least-privilege Ingress + Egress policies for all 8 components (`svc-embed` egress is strictly DNS + RustFS `:9000` with zero internet egress; `model-seed` egress allows DNS + RustFS `:9000` + public HTTPS `:443`).
- **`deploy/k8s/overlays/external-s3/`**:
  - Deletes the bundled `rustfs` `StatefulSet`, `Service`, and `NetworkPolicy`.
  - Patches `eidos-factory-config` for external AWS S3 / GCS / Cloudflare R2 / standalone RustFS.
  - Extends `api-index-egress`, `svc-embed-egress`, and `migration-egress` with outbound public HTTPS (`TCP 443`, excluding private/CGNAT/metadata CIDRs).

## 1. Provision Secrets

Never commit real credentials. Copy `deploy/k8s/base/secret.example.yaml` into your secret manager (External Secrets Operator, Sealed Secrets, or Vault), populate every placeholder, and apply to the `eidos-factory` namespace:

```bash
kubectl apply -f deploy/k8s/base/namespace.yaml
# Apply your populated Secrets from your secret manager before applying workloads
```

### Optional: GitHub App Installation Token Authentication

Instead of static PATs (`GITHUB_TOKEN`), register a GitHub App on your organization and grant **least-privilege permissions**:

- **Repository permissions — `Contents: Read`** (required for `git ls-remote`, clones, and fetches).
- **Repository permissions — `Webhooks: Read & Write`** (optional; only needed if enabling automated push webhook provisioning).
- **Metadata: Read** (granted automatically by GitHub).

Download the App's unencrypted RSA private key (`>= 2048`-bit PKCS#1 or PKCS#8 PEM), store it in `eidos-factory-github-app-secrets` under key `private-key.pem` (never commit it or store raw PEMs in PostgreSQL), and let `worker-indexer` mount it read-only at `/var/run/secrets/eidos-factory/github-app/private-key.pem` (`defaultMode: 292` / `0444`, `optional: true`; kubelet `..data` atomic-rotation symlinks inside `ALLOWED_SECRET_FILE_DIRS` are supported):

```bash
kubectl -n eidos-factory create secret generic eidos-factory-github-app-secrets \
  --from-file=private-key.pem=/path/to/github-app.private-key.pem
```

Then register GitHub repositories via `POST /v1/admin/repos` (or `PATCH /v1/admin/repos/{repo_id}`) with:

- `github_app_id`: numeric GitHub App ID
- `github_app_installation_id`: numeric org installation ID
- `github_app_private_key_file`: `/var/run/secrets/eidos-factory/github-app/private-key.pem` (or `github_app_private_key_env` for env-var injection)

Do not set `token_env` on GitHub App repositories. Existing PAT repositories continue using `token_env` unchanged alongside GitHub App repositories.

## 2. Apply Base Manifests (Bundled RustFS)

```bash
kubectl apply -k deploy/k8s/base
kubectl -n eidos-factory wait --for=condition=complete job/eidos-factory-migrate-api-index job/eidos-factory-migrate-worker-indexer --timeout=180s
kubectl -n eidos-factory wait --for=condition=complete job/eidos-factory-model-seed --timeout=900s
kubectl -n eidos-factory get pods,hpa,pdb
```

On a fresh apply, `eidos-factory-model-seed` retries object storage readiness for up to `EMBED_SEED_STORAGE_WAIT_SECONDS` (default `120s`) while RustFS binds its PVC, and `svc-embed` pods hold `/readyz` at `503` while retrying sync every `EMBED_MODEL_SYNC_RETRY_SECONDS` (default `5s`) until `model-manifest.json` appears and passes SHA-256 verification—automatically warming workers without manual pod restarts.

### Upgrading or Re-running `model-seed`

- **Immutable Job template**: Kubernetes forbids mutating a `Job`'s `spec.template` in place. Before re-applying manifests during image or model upgrades, remove the finished Job first:

  ```bash
  kubectl -n eidos-factory delete job eidos-factory-model-seed --ignore-not-found
  kubectl apply -k deploy/k8s/base
  ```

- **GitOps (Argo CD / Flux)**: Annotate `eidos-factory-model-seed` in your cluster overlay as a PreSync hook (`argocd.argoproj.io/hook: PreSync` with `argocd.argoproj.io/hook-delete-policy: BeforeHookCreation`) or enable Flux `force: true` so the Job recreates cleanly on every sync.
- **Zero-downtime model upgrades**: Prefer an immutable versioned `EMBED_MODEL_S3_PREFIX` (for example `models/harrier-oss-v1-0.6b/quantized-v2`) rather than overwriting an active prefix in place so running `svc-embed` replicas keep serving cleanly while the new prefix is seeded and rolled out.
- **Fully offline clusters (no internet egress on `model-seed`)**: Pre-populate a read-only PVC with the Harrier ONNX directory, mount it at `/staging`, remove TCP `443` from `model-seed-egress`, and override container `args` to `["python", "-m", "svc_embed.services.model_seed", "--local-dir", "/staging"]`.

## 3. Or Apply External S3 Overlay (AWS S3 / GCS / R2)

Customize `deploy/k8s/overlays/external-s3/patch-configmap-external-s3.yaml` (`S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, `S3_FORCE_PATH_STYLE`), populate `eidos-factory-storage-secrets` with your S3/R2/GCS HMAC credentials, and apply:

```bash
kubectl apply -k deploy/k8s/overlays/external-s3
```

## 4. Expose Ingress with TLS

Expose only:

- `api-index:8081` (developer clients + GitHub/GitLab webhooks)
- `web-console:3000` (operators — keep `CONSOLE_COOKIE_SECURE="true"` behind HTTPS termination)

Never expose `svc-embed:8082`, `worker-indexer:8083`, `postgres:5432`, or `rustfs:9001` publicly. Tighten `api-index-ingress` and `web-console-ingress` `from:` rules in your production overlay to match your Ingress Controller namespace.

## Pod Security Hardening

Every pod and container across `deploy/k8s/base/` enforces:

- `automountServiceAccountToken: false`
- `runAsNonRoot: true` (UID `70` Postgres, `10001` RustFS, `1000` all app containers)
- `seccompProfile.type: RuntimeDefault`
- `allowPrivilegeEscalation: false`
- `readOnlyRootFilesystem: true`
- `capabilities.drop: ["ALL"]`
- Explicit `sizeLimit` on every `emptyDir` volume and explicit CPU/memory `requests` + `limits`
- Zero `envFrom` directives (every secret key is bound explicitly via `secretKeyRef`)

## 5. Deploy with Helm (with Argo CD & Observability Pack)

`deploy/helm/eidos-factory/` ships a versioned Helm v3 chart (`apiVersion: v2`, `version: 0.1.0`) with strict JSON Schema validation (`values.schema.json`) mirroring every Kustomize security control above (`automountServiceAccountToken: false`, non-root UIDs `70`/`10001`/`1000`, `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]`, `defaultMode: 292` on the GitHub App Secret, `PORTAL_SIGNING_SECRET` strictly on `api-index`, and zero `envFrom`).

By default, the chart is **single-release-per-namespace** to preserve Kustomize Service/Deployment/NetworkPolicy name parity. In production, set `networkPolicies.apiIndexIngressFrom` and `networkPolicies.webConsoleIngressFrom` to match your Ingress Controller namespace/pod selectors.

### Standard Helm Install (Bundled PostgreSQL 18 + RustFS)

```bash
helm upgrade --install eidos-factory deploy/helm/eidos-factory \
  --namespace eidos-factory \
  --create-namespace
```

Fresh installs default `migrations.helmHooks.enabled=false` and `modelSeed.helmHooks.enabled=false` so `ConfigMap`, `Secret`, `postgres`, `rustfs`, `NetworkPolicies`, and Jobs are deployed together without hook deadlocks (`migrate.sh` and `model_seed.py` wait for PG/RustFS readiness, and `svc-embed` auto-recovers from `awaiting_seed`).

### External PostgreSQL / S3 & Argo CD PreSync Hooks

```bash
helm upgrade --install eidos-factory deploy/helm/eidos-factory \
  --namespace eidos-factory \
  --set postgresql.enabled=false \
  --set rustfs.enabled=false \
  --set externalS3.enabled=true \
  --set externalS3.endpointUrl=https://s3.us-east-1.amazonaws.com \
  --set externalS3.bucket=eidos-snapshots \
  --set externalS3.region=us-east-1 \
  --set externalS3.forcePathStyle=false \
  --set argocd.enabled=true
```

Enabling `argocd.enabled=true` annotates both migration Jobs (`sync-wave: "-2"`) and `model-seed` (`sync-wave: "-1"`) with `argocd.argoproj.io/hook: PreSync` and `argocd.argoproj.io/hook-delete-policy: BeforeHookCreation`, tags `ConfigMap`/`Secrets` with `sync-wave: "-3"`, and suppresses conflicting `helm.sh/hook` annotations. Both `argocd.enabled=true` and `helmHooks.enabled=true` expect external or pre-existing PostgreSQL, S3, `ConfigMap`, and `Secrets`. When `postgresql.enabled=false`, configure `postgresql.externalEgress` for RDS/Cloud SQL egress; for private/VPC S3 or MinIO endpoints, set `externalS3.egressCIDRs` and `externalS3.egressPort` (default `443`).

### Prometheus Operator & Grafana Dashboard

```bash
helm upgrade --install eidos-factory deploy/helm/eidos-factory \
  --namespace eidos-factory \
  --set monitoring.serviceMonitor.enabled=true \
  --set monitoring.prometheusRule.enabled=true \
  --set monitoring.grafanaDashboard.enabled=true \
  --set monitoring.scrapeNamespaceSelector.matchLabels.kubernetes\\.io/metadata\\.name=monitoring
```

- **`ServiceMonitor`** scrapes `/metrics` on `api-index:8081`, `svc-embed:8082`, and `worker-indexer:8083`. Setting `monitoring.scrapeNamespaceSelector` or `monitoring.scrapePodSelector` with an empty `networkPolicies.workerIndexerIngressFrom` restricts `:8083` strictly to the Prometheus scraper.
- **`PrometheusRule`** alerts on queue lag (`indexer_oldest_queued_job_age_seconds`), queue depth (`indexer_jobs_queued`), stale repos (`indexer_repos_stale_total`), poll failures (`indexer_poller_checks_total{outcome="failed"}`), discovery rate limits and webhook errors (`indexer_discovery_sources_synced_total`), `svc-embed` queue saturation, model sync degradation / integrity failure (`svc_embed_model_sync_status`), zero ready workers (`for: 5m`), and `api-index` 5xx rate (`eidos_api_http_requests_total`, excluding `/healthz`, `/readyz`, `/metrics`).
- **`GrafanaDashboard`** packages `deploy/helm/eidos-factory/dashboards/eidos-factory-overview.json` (using `${DS_PROMETHEUS}`) into a sidecar-labeled `ConfigMap`.
