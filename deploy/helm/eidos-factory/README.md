# Eidos Factory Helm Chart

Versioned Helm v3 chart (`apiVersion: v2`) mirroring the hardened Kustomize manifests in `deploy/k8s/base/` and `deploy/k8s/overlays/external-s3/`, with optional Argo CD `PreSync` hooks, native VictoriaStack (`VMServiceScrape` / `VMRule` for VictoriaMetrics and VictoriaLogs) + Grafana dashboards/datasources, and optional Prometheus Operator (`ServiceMonitor` / `PrometheusRule`) compatibility.

## Security Defaults

Every pod and container preserves strict least-privilege defaults:

- `automountServiceAccountToken: false`
- `runAsNonRoot: true` (UID/GID/fsGroup `70` PostgreSQL, `10001` RustFS, `1000` app workloads)
- `seccompProfile.type: RuntimeDefault`
- `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]`
- Explicit `sizeLimit` on every `emptyDir` (`6Gi` for `svc-embed` `/models` and `model-seed` `/staging`, `8Gi` for `worker-indexer` `/work`)
- `defaultMode: 292` (octal `0444`) on the optional GitHub App Secret volume in `worker-indexer`
- `PORTAL_SIGNING_SECRET` mounted strictly on `api-index`
- `DATABASE_URL` omitted from `svc-embed`, `web-console`, and `model-seed`
- Zero `envFrom` directives; `secrets.create: false` by default

## Quick Install (Bundled PostgreSQL 18 + RustFS)

Provision the trust-boundary Secrets from `deploy/k8s/base/secret.example.yaml` via External Secrets Operator, Sealed Secrets, or Vault in namespace `eidos-factory`, then install:

```bash
helm upgrade --install eidos-factory deploy/helm/eidos-factory \
  --namespace eidos-factory \
  --create-namespace
```

If installing into a namespace other than `eidos-factory`, override `config.S3_ENDPOINT_URL`, `config.API_INDEX_URL`, and `config.EMBED_SERVICE_URL` to match `<namespace>.svc.cluster.local`.

By default, this chart is **single-release-per-namespace** because `Service`, `Deployment`, `StatefulSet`, and `NetworkPolicy` resource names preserve 1-to-1 parity with `deploy/k8s/base/`.

Fresh installs keep `migrations.helmHooks.enabled=false` and `modelSeed.helmHooks.enabled=false` so `ConfigMap`, `Secret`, `postgres`, `rustfs`, `NetworkPolicies`, and Jobs are created together without deadlocking (`migrate.sh` and `model_seed.py` include built-in wait loops, and `svc-embed` auto-recovers from `awaiting_seed`).

In production, restrict ingress on `api-index:8081` and `web-console:3000` by setting `networkPolicies.apiIndexIngressFrom` and `networkPolicies.webConsoleIngressFrom` to your Ingress Controller namespace/pod selectors. When `monitoring.scrapeNamespaceSelector` or `monitoring.scrapePodSelector` is set and `networkPolicies.workerIndexerIngressFrom` is empty, `worker-indexer:8083` is restricted strictly to the Prometheus scraper.

## External PostgreSQL & External S3 (AWS S3, GCS, Cloudflare R2, Private MinIO)

```bash
helm upgrade --install eidos-factory deploy/helm/eidos-factory \
  --namespace eidos-factory \
  --set rustfs.enabled=false \
  --set externalS3.enabled=true \
  --set externalS3.endpointUrl=https://s3.us-east-1.amazonaws.com \
  --set externalS3.bucket=my-eidos-snapshots \
  --set externalS3.region=us-east-1 \
  --set externalS3.forcePathStyle=false
```

- Enabling `externalS3.enabled=true` omits the bundled `rustfs` `StatefulSet`, `Service`, `rustfs-ingress` `NetworkPolicy`, and `object-storage:9000` egress rules, updates the `S3_*` ConfigMap entries, and grants HTTPS (`TCP 443`, excluding private/CGNAT/link-local/metadata CIDRs) egress to `api-index-egress`, `svc-embed-egress`, `model-seed-egress`, and `migration-egress`.
- For private/VPC S3 or MinIO endpoints, set `externalS3.egressCIDRs` (e.g. `["10.30.0.0/16"]`) and `externalS3.egressPort` (default `443`).
- When `postgresql.enabled=false`, the chart omits `postgres-ingress` and accepts `postgresql.externalEgress` (list of `{to: [...], ports?: [...]}` entries, defaulting to TCP `postgresql.port`) so `api-index-egress`, `worker-indexer-egress`, and `migration-egress` reach RDS/Cloud SQL under strict NetworkPolicies.

## Argo CD PreSync & Helm Hooks

Enable GitOps hook annotations (`PreSync`, `BeforeHookCreation`, `sync-wave: "-2"` for schema migrations, `sync-wave: "-1"` for `model-seed`, and `sync-wave: "-3"` on `ConfigMap` / `Secrets`):

```bash
helm template eidos-factory deploy/helm/eidos-factory \
  --namespace eidos-factory \
  --set postgresql.enabled=false \
  --set rustfs.enabled=false \
  --set externalS3.enabled=true \
  --set argocd.enabled=true
```

When `argocd.enabled=true`, conflicting `helm.sh/hook` annotations are suppressed automatically. Both `argocd.enabled=true` and `migrations.helmHooks.enabled=true` / `modelSeed.helmHooks.enabled=true` expect external or pre-existing PostgreSQL, S3, `ConfigMap`, and `Secrets` (do not enable `PreSync`/`pre-install` hooks on a fresh install with bundled PostgreSQL/RustFS).

## VictoriaStack & Grafana Observability Pack

Use the ready-to-use [`values-victoriastack.yaml`](values-victoriastack.yaml) preset targeting [VictoriaStack](https://docs.victoriametrics.com/helm/victoria-metrics-k8s-stack/) (`VictoriaMetrics` + `VictoriaLogs` + `VictoriaTraces` via VictoriaMetrics Operator CRDs) and Grafana:

```bash
helm upgrade --install eidos-factory deploy/helm/eidos-factory \
  --namespace eidos-factory \
  -f deploy/helm/eidos-factory/values-victoriastack.yaml
```

Included artifacts:

- `templates/vmservicescrape.yaml` (`operator.victoriametrics.com/v1beta1` `VMServiceScrape`): scrapes `/metrics` on `api-index:8081` (`http`), `svc-embed:8082` (`http`), and `worker-indexer:8083` (`ops`) using `relabelConfigs` / `metricRelabelConfigs`.
- `templates/vmrule.yaml` (`operator.victoriametrics.com/v1beta1` `VMRule`):
  - Metrics alerting rule (`<fullname>-alerts`, groups explicitly tagged `type: prometheus`): 11 alerts covering queue lag (`indexer_oldest_queued_job_age_seconds`), queue depth (`indexer_jobs_queued`), stale repos (`indexer_repos_stale_total`), poll failures (`indexer_poller_checks_total{outcome="failed"}`), discovery rate limits & webhook errors (`indexer_discovery_sources_synced_total`), `svc-embed` queue saturation / model sync degraded / integrity error (`svc_embed_model_sync_status`) / no ready workers (`for: 5m`), and `api-index` 5xx rate (`eidos_api_http_requests_total`, excluding `/healthz`, `/readyz`, `/metrics`).
  - Optional **VictoriaLogs LogsQL** alerting rule (`<fullname>-logs-alerts`, group explicitly tagged `type: vlogs`): alerts on `ERROR`/`CRITICAL` log spikes, `svc-embed` model integrity failure logs, and `api-index` ephemeral portal signing key fallback warnings using exact `JsonLogFormatter` fields (`service`, `level`, `_msg`/`message`). Because a `VMAlert` binds a single datasource, `values-victoriastack.yaml` leaves `monitoring.vmLogsRule.enabled=false` until you deploy a dedicated VictoriaLogs `VMAlert` selecting `eidos-factory.io/rule-type: vlogs` (and exclude that label from your metrics `VMAlert`).
- `templates/grafana-datasources-configmap.yaml`: optional sidecar-labeled (`grafana_datasource: "1"`) ConfigMap provisioning `VictoriaMetrics` (`type: prometheus`; set `victoriametrics-metrics-datasource` only if using Explore or updating `eidos-factory-overview.json`), `VictoriaLogs` (`type: victoriametrics-logs-datasource`), and optional `VictoriaTraces` (`type: jaeger` at `/select/jaeger`, disabled by default because `eidos-factory` does not emit OTLP traces yet). Keep `monitoring.grafanaDatasources.enabled=false` when `victoria-metrics-k8s-stack` already provisions those datasources.
- `dashboards/eidos-factory-overview.json`: importable Grafana metrics dashboard (using `${DS_PROMETHEUS}`, compatible with VictoriaMetrics' Prometheus API and Prometheus) covering API latency/errors/downloads/webhooks, worker queue/throughput/poller/discovery/GC, and `svc-embed` model sync/workers/latency.
- `dashboards/eidos-factory-logs.json`: importable Grafana VictoriaLogs dashboard (using `${DS_VICTORIALOGS}` / `victoriametrics-logs-datasource`) covering log volume by service/level, model integrity & ephemeral portal key signals, top noisy loggers, and filterable live streams. Note: Grafana sidecar provisioning does not substitute `__inputs` placeholders, so select your provisioned datasource once on first open (or replace `${DS_*}` before provisioning).
- **Security reminder**: redact `/portal/<ticket>` and `/v1/portal/<ticket>` in Ingress controller access logs and log shippers (`vlagent` / Vector / Fluent Bit) before shipping logs to VictoriaLogs.
- **Legacy Prometheus Operator compatibility**: `templates/servicemonitor.yaml` and `templates/prometheusrule.yaml` remain available behind `monitoring.serviceMonitor.enabled` and `monitoring.prometheusRule.enabled` (both default `false`; VM Operator also converts them automatically).

## Key Values

| Value | Default | Description |
| --- | --- | --- |
| `global.imageRegistry` | `""` | Optional registry mirror prefix |
| `secrets.create` | `false` | Set `true` only for ephemeral dev/CI installs (validates mandatory keys via `required`) |
| `postgresql.enabled` | `true` | Bundled PostgreSQL 18 StatefulSet (UID `70`) |
| `postgresql.externalEgress` | `[]` | External PG NetworkPolicy egress entries when `postgresql.enabled=false` |
| `rustfs.enabled` | `true` | Bundled RustFS StatefulSet (UID `10001`) |
| `externalS3.enabled` | `false` | Switch to external AWS S3 / GCS / R2 / MinIO |
| `externalS3.egressCIDRs` | `[]` | Optional private/VPC CIDRs replacing public `0.0.0.0/0` HTTPS egress |
| `externalS3.egressPort` | `443` | TCP port used with `externalS3.egressCIDRs` |
| `migrations.helmHooks.enabled` | `false` | Enable `helm.sh/hook: pre-install,pre-upgrade` on migration Jobs (external DB/upgrades only) |
| `modelSeed.helmHooks.enabled` | `false` | Enable `helm.sh/hook: pre-install,pre-upgrade` on `model-seed` (external S3/upgrades only) |
| `argocd.enabled` | `false` | Emit Argo CD `PreSync` + `BeforeHookCreation` + sync-wave annotations (external DB/S3/upgrades only) |
| `ingress.enabled` | `false` | Expose `api-index` and `web-console` only (redact `/portal/*` in access logs) |
| `networkPolicies.enabled` | `true` | Least-privilege Ingress/Egress NetworkPolicies |
| `monitoring.vmServiceScrape.enabled` | `false` | Render VictoriaMetrics Operator `VMServiceScrape` resources |
| `monitoring.vmRule.enabled` | `false` | Render metrics `VMRule` (`type: prometheus`) |
| `monitoring.vmLogsRule.enabled` | `false` | Render VictoriaLogs LogsQL `VMRule` (`type: vlogs`) |
| `monitoring.grafanaDatasources.enabled` | `false` | Render Grafana sidecar datasource `ConfigMap` (standalone Grafana only) |
| `monitoring.grafanaDashboard.enabled` | `false` | Render Grafana sidecar dashboard `ConfigMap` |
| `monitoring.grafanaDashboard.includeLogsDashboard` | `true` | Bundle `dashboards/eidos-factory-logs.json` alongside the overview dashboard |
| `monitoring.serviceMonitor.enabled` | `false` | Legacy Prometheus Operator `ServiceMonitor` resources |
| `monitoring.prometheusRule.enabled` | `false` | Legacy Prometheus Operator `PrometheusRule` |
