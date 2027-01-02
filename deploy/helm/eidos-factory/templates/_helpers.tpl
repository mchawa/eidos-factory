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
Common labels applied to all resources.
*/}}
{{- define "eidos-factory.labels" -}}
helm.sh/chart: {{ include "eidos-factory.chart" . }}
app.kubernetes.io/name: {{ include "eidos-factory.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: eidos-factory
{{- with .Values.commonLabels }}
{{ toYaml . }}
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
Render container image respecting global.imageRegistry.
Usage: {{ include "eidos-factory.image" (dict "global" .Values.global "image" .Values.apiIndex.image) }}
*/}}
{{- define "eidos-factory.image" -}}
{{- $registry := .global.imageRegistry | default "" -}}
{{- if $registry -}}
{{- printf "%s/%s:%s" ($registry | trimSuffix "/") .image.repository .image.tag -}}
{{- else -}}
{{- printf "%s:%s" .image.repository .image.tag -}}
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
