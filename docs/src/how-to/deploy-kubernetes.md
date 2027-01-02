# Deploy on Kubernetes

`deploy/k8s/` provides cloud-agnostic Kustomize manifests hardened for production multi-replica deployments across any CNCF-conformant Kubernetes cluster (EKS, GKE, AKS, k3s, or bare-metal).

## Manifest Overview

- **`deploy/k8s/base/`**:
  - `namespace.yaml` — `eidos-factory` namespace.
  - `configmap.yaml` — non-secret configuration (`S3_*`, `API_INDEX_URL`, `EMBED_*`, `INDEXER_*`).
  - `secret.example.yaml` — **6 least-privilege Secrets** partitioned by trust boundary (`db`, `storage`, `api`, `embed`, `indexer`, `console`), plus optional `eidos-factory-github-app-secrets` mounted read-only into `worker-indexer` only. Intentionally omitted from `kustomization.yaml`.
  - `postgres.yaml` — PostgreSQL 18 `StatefulSet` (UID/GID/fsGroup `70`, `PGDATA=/var/lib/postgresql/18/docker`, 20Gi PVC).
  - `rustfs.yaml` — Apache-2.0 RustFS `StatefulSet` (`rustfs/rustfs:1.1.0`, UID/GID/fsGroup `10001`, ports `9000`/`9001`, 50Gi PVC).
  - `migrate-job.yaml` — two independent per-service `Job`s with bounded `activeDeadlineSeconds: 600` and `ttlSecondsAfterFinished: 86400`: `eidos-factory-migrate-api-index` (`/app/apps/api-index/scripts/migrate.sh`: `python -m api_index.db.migrate` + conditional idempotent S3 bucket initialization honoring `S3_AUTO_CREATE_BUCKET`) and `eidos-factory-migrate-worker-indexer` (`/app/apps/worker-indexer/scripts/migrate.sh`: `python -m worker_indexer.db.migrate`).
  - `model-seed-job.yaml` — one-shot idempotent CPU/ONNX `Job` (`eidos-factory-model-seed`, `activeDeadlineSeconds: 1800`, `ttlSecondsAfterFinished: 86400`, running `python -m svc_embed.services.model_seed`) that downloads pinned Harrier ONNX weights directly over HTTPS, uploads payload artifacts first, and publishes `model-manifest.json` last into RustFS/S3 (required only for default `EMBED_BACKEND=harrier`; skipped in `openai_compat` mode).
  - `api-index.yaml` — `Service` (`:8081`), `Deployment` (`replicas: 2`), `HPA` (`2..10`), `PDB` (`minAvailable: 1`).
  - `svc-embed.yaml` — `Service` (`:8082`), `Deployment` (`replicas: 2`, **zero `DATABASE_URL`**, `HF_HUB_OFFLINE=1`, `startupProbe` + `preStop` sleep + `terminationGracePeriodSeconds: 45`, required non-optional S3 secrets in default `EMBED_BACKEND=harrier` mode or optional `EMBED_BACKEND=openai_compat`), `HPA` (`2..8`), `PDB` (`minAvailable: 1`).
  - `worker-indexer.yaml` — `Service` (`:8083`), `Deployment` (`replicas: 2`, zero webhook verification secrets), `HPA` (`2..10`), `PDB` (`minAvailable: 1`).
  - `web-console.yaml` — `Service` (`:3000`), `Deployment` (`replicas: 2`, **zero `DATABASE_URL`**), `PDB` (`minAvailable: 1`).
  - `networkpolicy.yaml` — strict least-privilege Ingress + Egress policies for all 8 components (`svc-embed-ingress` allows `api-index`, `worker-indexer`, and `monitoring` namespace scrapers on `:8082`; `worker-indexer-ingress` restricts `:8083` to `monitoring` namespace and same-namespace pods; `svc-embed-egress` is strictly DNS + RustFS `:9000` with zero internet egress by default; `model-seed` egress allows DNS + RustFS `:9000` + public HTTPS `:443`).
- **`deploy/k8s/overlays/external-s3/`**:
  - Uses explicit `target:` selectors (`namespace: eidos-factory`) to delete the bundled `rustfs` `StatefulSet`, `Service`, and `NetworkPolicy`.
  - Patches `eidos-factory-config` for external AWS S3 / GCS / Cloudflare R2 / standalone RustFS (including `S3_AUTO_CREATE_BUCKET: "false"` for pre-provisioned least-privilege buckets).
  - Replaces the bundled `object-storage:9000` egress rule (`op: test` + `op: replace`) with outbound public HTTPS (`TCP 443`, excluding private/CGNAT/metadata CIDRs) on `api-index-egress`, `svc-embed-egress`, and `migration-egress`, and removes (`op: test` + `op: remove`) the dangling `object-storage:9000` rule from `model-seed-egress` and `worker-indexer-egress`.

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

On a fresh apply, `api-index` and `worker-indexer` hold `/readyz` at `503` (verifying core PostgreSQL tables exist via `to_regclass`) until the migration Jobs finish, `eidos-factory-model-seed` retries object storage readiness for up to `EMBED_SEED_STORAGE_WAIT_SECONDS` (default `120s`) while RustFS binds its PVC, and `svc-embed` starts Harrier sync/warmup in a non-blocking background task (returning `200` on `/healthz` with `startupProbe` protection while holding `/readyz` at `503` and retrying with bounded exponential backoff until `model-manifest.json` passes SHA-256 verification) — automatically becoming ready without manual pod restarts.

### Upgrading or Re-running Migration Jobs & `model-seed`

- **Immutable Job template (Delete Before Re-apply)**: Kubernetes forbids mutating an existing `Job`'s `spec.template` in place (HTTP `422`). Both migration Jobs (`activeDeadlineSeconds: 600`, `ttlSecondsAfterFinished: 86400`) and `eidos-factory-model-seed` (`activeDeadlineSeconds: 1800`, `ttlSecondsAfterFinished: 86400`) auto-clean after 24 hours, but during same-day image, schema, or model upgrades you **must** delete any existing finished Jobs before running `kubectl apply -k`:

  ```bash
  kubectl -n eidos-factory delete job \
    eidos-factory-migrate-api-index \
    eidos-factory-migrate-worker-indexer \
    eidos-factory-model-seed \
    --ignore-not-found
  kubectl apply -k deploy/k8s/base
  kubectl -n eidos-factory wait --for=condition=complete \
    job/eidos-factory-migrate-api-index \
    job/eidos-factory-migrate-worker-indexer \
    --timeout=180s
  ```

- **Helm & GitOps Hook Alternatives**:
  - **Helm**: When using `deploy/helm/eidos-factory/` against external or pre-existing PostgreSQL/S3, set `--set migrations.helmHooks.enabled=true` (and `--set modelSeed.helmHooks.enabled=true` for `harrier` mode) to run migrations as ordered `pre-install,pre-upgrade` Helm hooks (`before-hook-creation` cleanup) before Deployments roll out.
  - **Argo CD / Flux**: In Helm, set `--set argocd.enabled=true` to annotate both migrate Jobs (`sync-wave: "-2"`) and `model-seed` (`sync-wave: "-1"`) with `argocd.argoproj.io/hook: PreSync` and `argocd.argoproj.io/hook-delete-policy: BeforeHookCreation`. In raw Kustomize, add those same PreSync annotations in your cluster overlay or enable Flux `force: true` so Jobs recreate cleanly on every sync.
- **Zero-downtime model upgrades**: Prefer an immutable versioned `EMBED_MODEL_S3_PREFIX` (for example `models/harrier-oss-v1-0.6b/quantized-v2`) rather than overwriting an active prefix in place so running `svc-embed` replicas keep serving cleanly while the new prefix is seeded and rolled out.
- **Fully offline clusters (no internet egress on `model-seed`)**: Pre-populate a read-only PVC with the Harrier ONNX directory, mount it at `/staging`, remove TCP `443` from `model-seed-egress`, and override container `args` to `["python", "-m", "svc_embed.services.model_seed", "--local-dir", "/staging"]`.

## 3. Or Apply External S3 Overlay (AWS S3 / GCS / R2)

Customize `deploy/k8s/overlays/external-s3/patch-configmap-external-s3.yaml` (`S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, `S3_FORCE_PATH_STYLE`, `S3_AUTO_CREATE_BUCKET: "false"` for pre-provisioned least-privilege IAM buckets), populate `eidos-factory-storage-secrets` with your S3/R2/GCS HMAC credentials, and apply:

```bash
kubectl apply -k deploy/k8s/overlays/external-s3
```

## 4. Optional: OpenAI-Compatible Embedding Backend (`EMBED_BACKEND=openai_compat`)

To point `svc-embed` at OpenAI, Azure OpenAI, Google Gemini (OpenAI-compat), or an in-cluster Ollama / vLLM / TEI service instead of running local Harrier ONNX workers, layer a Kustomize overlay on top of `deploy/k8s/base` (or `deploy/k8s/overlays/external-s3`):

1. **Skip `eidos-factory-model-seed`**: In `openai_compat` mode, `svc-embed` skips RustFS/S3 model-cache sync and `/models` completely. Delete `Job/eidos-factory-model-seed` (and `NetworkPolicy/model-seed-egress`) in your overlay—no Harrier weights need to be seeded into S3/RustFS—and you can lower `svc-embed` memory requests/limits (e.g. `256Mi`/`512Mi`).
2. **Store `EMBED_UPSTREAM_API_KEY` strictly in `eidos-factory-embed-secrets`**: Bind it explicitly via `secretKeyRef` (never `envFrom`) on the `svc-embed` container only; never expose it to `api-index`, `worker-indexer`, or `web-console`. Leave `EMBED_UPSTREAM_API_KEY` omitted/empty for unauthenticated in-cluster Ollama/vLLM/TEI.
3. **Configure `eidos-factory-config` and `svc-embed` env bindings**:
   - **OpenAI**: `EMBED_BACKEND: "openai_compat"`, `EMBED_UPSTREAM_URL: "https://api.openai.com/v1/embeddings"`, `EMBED_UPSTREAM_MODEL: "text-embedding-3-small"`, `EMBED_UPSTREAM_DIMENSIONS: "1024"`, `EMBED_UPSTREAM_ENCODING_FORMAT: "base64"`.
   - **Azure OpenAI**: `EMBED_BACKEND: "openai_compat"`, `EMBED_UPSTREAM_URL: "https://<resource>.openai.azure.com/openai/deployments/<deployment>/embeddings?api-version=2024-02-01"`, `EMBED_UPSTREAM_MODEL: "<deployment>"`, `EMBED_UPSTREAM_API_KEY_HEADER: "api-key"`, `EMBED_UPSTREAM_DIMENSIONS: "1024"`.
   - **Gemini (OpenAI-compat)**: `EMBED_BACKEND: "openai_compat"`, `EMBED_UPSTREAM_URL: "https://generativelanguage.googleapis.com/v1beta/openai/embeddings"`, `EMBED_UPSTREAM_MODEL: "gemini-embedding-001"`, `EMBED_UPSTREAM_DIMENSIONS: "1024"`.
   - **In-cluster Ollama / vLLM / TEI**: `EMBED_BACKEND: "openai_compat"`, `EMBED_UPSTREAM_URL: "http://vllm.ml.svc.cluster.local:8000/v1/embeddings"` (or Ollama `:11434`, TEI `:8080`), `EMBED_UPSTREAM_MODEL: "bge-m3"`, `EMBED_UPSTREAM_ENCODING_FORMAT: "none"`, optional `EMBED_QUERY_PREFIX: "query: "` and `EMBED_DOC_PREFIX: "passage: "`.
4. **Update `svc-embed-egress` `NetworkPolicy` (Required!)**:

!!! warning "Base `svc-embed-egress` Blocks Internet Egress"
    The base `deploy/k8s/base/networkpolicy.yaml` restricts `svc-embed` strictly to CoreDNS (`53`/`5353`) and bundled RustFS (`9000`) to keep local Harrier ONNX air-gapped. If you enable `EMBED_BACKEND=openai_compat` against an **external cloud provider** (OpenAI, Azure OpenAI, Gemini) without extending `svc-embed-egress`, outbound `POST /v1/embeddings` calls will time out (`504`/`503`).

Patch `NetworkPolicy/svc-embed-egress` in your overlay to allow **only** the required upstream egress while keeping PostgreSQL (`5432`) and private/CGNAT/loopback/metadata (`169.254.0.0/16`) CIDRs blocked:

```yaml
# External cloud provider (OpenAI / Azure OpenAI / Gemini) — JSON 6902 patch on NetworkPolicy/svc-embed-egress
# (same hardened ipBlock pattern used in deploy/k8s/overlays/external-s3/patch-networkpolicy-external-s3.yaml;
#  narrow cidr further to your egress gateway or provider IP range where possible)
- op: add
  path: /spec/egress/-
  value:
    to:
      - ipBlock:
          cidr: 0.0.0.0/0
          except:
            - 10.0.0.0/8
            - 100.64.0.0/10
            - 127.0.0.0/8
            - 172.16.0.0/12
            - 192.168.0.0/16
            - 169.254.0.0/16
    ports:
      - protocol: TCP
        port: 443
```

For an **in-cluster** Ollama / vLLM / TEI deployment, prefer a targeted `namespaceSelector` + `podSelector` rule on the model server's TCP port (e.g. `11434`, `8000`, or `8080`) instead of opening public `TCP 443`.

## 5. Expose Ingress with TLS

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

## 6. Deploy with Helm (with Argo CD & Observability Pack)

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

### VictoriaStack & Grafana Observability

Install [VictoriaStack](https://docs.victoriametrics.com/helm/victoria-metrics-k8s-stack/) (`victoria-metrics-k8s-stack` with VictoriaMetrics Operator, `VMSingle`/`VMCluster`, `VMAgent`, `VMAlert`, `VMAlertmanager`, Grafana, plus optional `VLSingle`/`VLAgent` for VictoriaLogs) into namespace `monitoring`:

```bash
helm repo add vm https://victoriametrics.github.io/helm-charts/
helm repo update
helm upgrade --install vmstack vm/victoria-metrics-k8s-stack \
  --namespace monitoring \
  --create-namespace \
  --set grafana.enabled=true \
  --set grafana.plugins='{victoriametrics-logs-datasource}' \
  --set grafana.sidecar.dashboards.enabled=true \
  --set grafana.sidecar.dashboards.searchNamespace=ALL
```

> **Note (VictoriaLogs alerts & collection):** Because each `VMAlert` binds a single datasource, `values-victoriastack.yaml` keeps `monitoring.vmLogsRule.enabled=false` so stock `victoria-metrics-k8s-stack` does not fail evaluating `type: vlogs` rules on its metrics `VMAlert`. Enable `monitoring.vmLogsRule.enabled=true` once you run a dedicated VictoriaLogs-backed `VMAlert` (or route via `vmauth`) with `ruleSelector.matchLabels` matching `eidos-factory.io/rule-type: vlogs` (and exclude that label from your metrics `VMAlert`). When shipping structured JSON stdout logs from `api-index`, `svc-embed`, and `worker-indexer` into VictoriaLogs, map `message` to `_msg` (for example `VLAgent` `k8sCollector.msgFields: ["message"]` or HTTP ingest parameter `_msg_field=message`) — the bundled `VMRule` and dashboard match both `_msg` and `message`. **Always redact `/portal/<ticket>` and `/v1/portal/<ticket>`** in Ingress access logs and log shipper pipelines before ingesting into VictoriaLogs so bearer portal tickets are never stored in logs.

Then install or upgrade `eidos-factory` with the bundled VictoriaStack preset (`deploy/helm/eidos-factory/values-victoriastack.yaml`):

```bash
helm upgrade --install eidos-factory deploy/helm/eidos-factory \
  --namespace eidos-factory \
  -f deploy/helm/eidos-factory/values-victoriastack.yaml
```

- **`VMServiceScrape`** (`operator.victoriametrics.com/v1beta1`) instructs `VMAgent` to scrape `/metrics` on `api-index:8081` (`http`), `svc-embed:8082` (`http`), and `worker-indexer:8083` (`ops`). Setting `monitoring.scrapeNamespaceSelector` or `monitoring.scrapePodSelector` with an empty `networkPolicies.workerIndexerIngressFrom` restricts `:8083` strictly to the metrics scraper.
- **`VMRule` (metrics, `type: prometheus`)** alerts on queue lag (`indexer_oldest_queued_job_age_seconds`), queue depth (`indexer_jobs_queued`), stale repos (`indexer_repos_stale_total`), poll failures (`indexer_poller_checks_total{outcome="failed"}`), discovery rate limits and webhook errors (`indexer_discovery_sources_synced_total`), `svc-embed` queue saturation, model sync degradation / integrity failure (`svc_embed_model_sync_status`), zero ready workers (`for: 5m`), and `api-index` 5xx rate (`eidos_api_http_requests_total`, excluding `/healthz`, `/readyz`, `/metrics`).
- **`VMRule` (VictoriaLogs, `type: vlogs`)** alerts on `ERROR`/`CRITICAL` log spikes across all three Python services, `svc-embed` model integrity verification error logs, and `api-index` ephemeral portal signing key fallback warnings using exact `JsonLogFormatter` fields (`service`, `level`, `_msg`/`message`), omitting `_time:` so `vmalert` applies the group `interval` and supports backfilling.
- **`GrafanaDatasources`** (opt-in `monitoring.grafanaDatasources.enabled=true` for standalone Grafana only; keep `false` when `victoria-metrics-k8s-stack` already provisions `VictoriaMetrics` and `VictoriaLogs`) provisions `VictoriaMetrics` (`type: prometheus`, or `victoriametrics-metrics-datasource` for Explore/custom dashboards), `VictoriaLogs` (`type: victoriametrics-logs-datasource`), and optional `VictoriaTraces` (`type: jaeger` at `/select/jaeger`, disabled by default because `eidos-factory` does not emit OTLP traces yet).
- **`GrafanaDashboard`** packages `deploy/helm/eidos-factory/dashboards/eidos-factory-overview.json` (`${DS_PROMETHEUS}`, compatible with VictoriaMetrics' Prometheus API) and `deploy/helm/eidos-factory/dashboards/eidos-factory-logs.json` (`${DS_VICTORIALOGS}` / `victoriametrics-logs-datasource`) into a sidecar-labeled `ConfigMap`. Sidecar provisioning does not substitute `__inputs` placeholders, so select the provisioned datasource once on first open (or replace `${DS_*}` with its UID).
- **Legacy Prometheus Operator compatibility**: `monitoring.serviceMonitor.enabled` and `monitoring.prometheusRule.enabled` remain available (both default `false`).
