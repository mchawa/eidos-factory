{{/*
Expand the name of the chart.
*/}}
{{- define "eidos-factory.name" -}}
{{- default .Chart.Name .Values.global.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "eidos-factory.fullname" -}}
{{- if .Values.global.fullnameOverride -}}
{{- .Values.global.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.global.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Chart label value.
*/}}
{{- define "eidos-factory.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Common non-selector labels applied to all resources (safe to combine with selectorLabels without duplicate keys).
*/}}
{{- define "eidos-factory.metadataLabels" -}}
helm.sh/chart: {{ include "eidos-factory.chart" . }}
app.kubernetes.io/name: {{ include "eidos-factory.name" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: eidos-factory
{{- range $k, $v := .Values.commonLabels }}
{{ $k }}: {{ $v | toString | quote }}
{{- end }}
{{- end -}}

{{/*
Common labels applied to standalone resources that do not include selectorLabels.
*/}}
{{- define "eidos-factory.labels" -}}
{{ include "eidos-factory.metadataLabels" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
Merged standalone labels with extra overrides deduplicated and coerced to strings.
Usage: {{ include "eidos-factory.mergedLabels" (dict "context" . "extra" .Values.monitoring.vmRule.additionalLabels) }}
*/}}
{{- define "eidos-factory.mergedLabels" -}}
{{- $ctx := .context -}}
{{- $out := dict
  "helm.sh/chart" (include "eidos-factory.chart" $ctx)
  "app.kubernetes.io/name" (include "eidos-factory.name" $ctx)
  "app.kubernetes.io/version" ($ctx.Chart.AppVersion | toString)
  "app.kubernetes.io/managed-by" $ctx.Release.Service
  "app.kubernetes.io/part-of" "eidos-factory"
  "app.kubernetes.io/instance" $ctx.Release.Name
-}}
{{- range $k, $v := ($ctx.Values.commonLabels | default dict) }}
{{- $_ := set $out $k ($v | toString) }}
{{- end }}
{{- range $k, $v := (.extra | default dict) }}
{{- $_ := set $out $k ($v | toString) }}
{{- end }}
{{- range $i, $k := (keys $out | sortAlpha) }}
{{- if $i }}{{ "\n" }}{{ end }}{{ $k }}: {{ index $out $k | quote }}
{{- end }}
{{- end -}}

{{/*
Common annotations applied across chart resources.
*/}}
{{- define "eidos-factory.commonAnnotations" -}}
{{- with .Values.commonAnnotations }}
{{- toYaml . }}
{{- end }}
{{- end -}}

{{/*
Component selector labels preserving Kustomize `app` and `app.kubernetes.io/component` parity.
Usage: {{ include "eidos-factory.selectorLabels" (dict "context" . "app" "api-index" "component" "api-index") }}
*/}}
{{- define "eidos-factory.selectorLabels" -}}
app: {{ .app }}
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/instance: {{ .context.Release.Name }}
{{- end -}}

{{/*
Render container image respecting global.imageRegistry and empty tag (digest pinning).
Usage: {{ include "eidos-factory.image" (dict "global" .Values.global "image" .Values.apiIndex.image) }}
*/}}
{{- define "eidos-factory.image" -}}
{{- $registry := .global.imageRegistry | default "" -}}
{{- $repo := .image.repository -}}
{{- $tag := .image.tag | default "" -}}
{{- if $registry -}}
{{- $repo = printf "%s/%s" ($registry | trimSuffix "/") $repo -}}
{{- end -}}
{{- if $tag -}}
{{- printf "%s:%s" $repo $tag -}}
{{- else -}}
{{- $repo -}}
{{- end -}}
{{- end -}}

{{/*
Canonical ConfigMap name.
*/}}
{{- define "eidos-factory.configMapName" -}}
{{- printf "%s-config" (include "eidos-factory.fullname" .) -}}
{{- end -}}

{{/*
Checksum annotation for ConfigMap rollout tracking.
*/}}
{{- define "eidos-factory.configChecksum" -}}
{{ include (print $.Template.BasePath "/configmap.yaml") . | sha256sum }}
{{- end -}}

{{/*
Whether bundled RustFS should be rendered (disabled if rustfs.enabled=false OR externalS3.enabled=true).
*/}}
{{- define "eidos-factory.bundledRustfsEnabled" -}}
{{- if and .Values.rustfs.enabled (not .Values.externalS3.enabled) -}}true{{- else -}}false{{- end -}}
{{- end -}}

{{/*
Hook annotations for PreSync/pre-install Jobs.
Usage: {{ include "eidos-factory.jobHookAnnotations" (dict "context" . "helmEnabled" .Values.migrations.helmHooks.enabled "wave" .Values.argocd.migrationSyncWave) }}
*/}}
{{- define "eidos-factory.jobHookAnnotations" -}}
{{- if .context.Values.argocd.enabled -}}
argocd.argoproj.io/hook: PreSync
argocd.argoproj.io/hook-delete-policy: {{ .context.Values.argocd.hookDeletePolicy | quote }}
argocd.argoproj.io/sync-wave: {{ .wave | quote }}
{{- else if .helmEnabled -}}
helm.sh/hook: pre-install,pre-upgrade
helm.sh/hook-weight: {{ .wave | quote }}
helm.sh/hook-delete-policy: before-hook-creation
{{- end -}}
{{- end -}}

{{/*
Shared DNS egress rule allowing kube-dns and CoreDNS on TCP/UDP 53 and 5353.
*/}}
{{- define "eidos-factory.dnsEgressRule" -}}
- to:
    - namespaceSelector: {}
      podSelector:
        matchLabels:
          k8s-app: kube-dns
    - namespaceSelector: {}
      podSelector:
        matchLabels:
          app.kubernetes.io/name: coredns
  ports:
    - protocol: UDP
      port: 53
    - protocol: TCP
      port: 53
    - protocol: UDP
      port: 5353
    - protocol: TCP
      port: 5353
{{- end -}}

{{/*
PostgreSQL egress rule for bundled StatefulSet or external RDS/Cloud SQL peers.
*/}}
{{- define "eidos-factory.postgresEgressRule" -}}
{{- if .Values.postgresql.enabled -}}
- to:
    - podSelector:
        matchLabels:
          app.kubernetes.io/component: persistence
  ports:
    - protocol: TCP
      port: {{ .Values.postgresql.port }}
{{- else -}}
{{- range .Values.postgresql.externalEgress }}
- to:
    {{- toYaml .to | nindent 4 }}
  ports:
    {{- if .ports }}
    {{- toYaml .ports | nindent 4 }}
    {{- else }}
    - protocol: TCP
      port: {{ $.Values.postgresql.port }}
    {{- end }}
{{- end }}
{{- end -}}
{{- end -}}

{{/*
Public HTTPS egress rule excluding private/CGNAT/link-local/metadata CIDRs.
*/}}
{{- define "eidos-factory.publicHttpsEgressRule" -}}
- to:
    - ipBlock:
        cidr: 0.0.0.0/0
        except:
          {{- range .Values.networkPolicies.privateCIDRExceptions }}
          - {{ . | quote }}
          {{- end }}
  ports:
    - protocol: TCP
      port: 443
{{- end -}}

{{/*
External S3/MinIO egress rule (private CIDRs + egressPort when configured, else public HTTPS 443).
*/}}
{{- define "eidos-factory.externalS3EgressRule" -}}
{{- if .Values.externalS3.egressCIDRs -}}
- to:
    {{- range .Values.externalS3.egressCIDRs }}
    - ipBlock:
        cidr: {{ . | quote }}
    {{- end }}
  ports:
    - protocol: TCP
      port: {{ .Values.externalS3.egressPort | default 443 }}
{{- else -}}
{{- include "eidos-factory.publicHttpsEgressRule" . }}
{{- end -}}
{{- end -}}
