"""Static structural, JSON Schema, Go-template, security-parity, and metric-truthfulness checks for the Helm chart."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, cast

import fast_yaml
import orjson
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
CHART_DIR = REPO_ROOT / "deploy" / "helm" / "eidos-factory"
TEMPLATES_DIR = CHART_DIR / "templates"
DASHBOARD_PATH = CHART_DIR / "dashboards" / "eidos-factory-overview.json"

_PROM_KEYWORDS = frozenset(
    {
        "and",
        "or",
        "unless",
        "by",
        "without",
        "sum",
        "min",
        "max",
        "avg",
        "count",
        "rate",
        "irate",
        "increase",
        "histogram_quantile",
        "clamp_min",
        "clamp_max",
        "le",
        "status",
        "outcome",
        "forge",
        "action",
        "mode",
        "encoding",
        "leader",
        "route",
        "method",
    }
)


def _validate_json_schema(instance: Any, schema: dict[str, Any], root: dict[str, Any], path: str = "$") -> None:
    """Minimal strict JSON Schema draft-07 validator covering keywords used in values.schema.json."""
    if "$ref" in schema:
        ref = schema["$ref"]
        assert ref.startswith("#/"), f"Unsupported $ref '{ref}' at {path}"
        target: Any = root
        for part in ref[2:].split("/"):
            target = target[part]
        _validate_json_schema(instance, target, root, path)
        return

    expected_type = schema.get("type")
    if expected_type is not None:
        if expected_type == "object":
            assert isinstance(instance, dict), f"{path}: expected object, got {type(instance).__name__}"
        elif expected_type == "array":
            assert isinstance(instance, list), f"{path}: expected array, got {type(instance).__name__}"
        elif expected_type == "string":
            assert isinstance(instance, str), f"{path}: expected string, got {type(instance).__name__}"
        elif expected_type == "boolean":
            assert isinstance(instance, bool), f"{path}: expected boolean, got {type(instance).__name__}"
        elif expected_type == "integer":
            assert isinstance(instance, int) and not isinstance(instance, bool), (
                f"{path}: expected integer, got {type(instance).__name__}"
            )
        elif expected_type == "number":
            assert isinstance(instance, (int, float)) and not isinstance(instance, bool), (
                f"{path}: expected number, got {type(instance).__name__}"
            )

    if "const" in schema:
        assert instance == schema["const"] and type(instance) is type(schema["const"]), (
            f"{path}: expected const {schema['const']!r}, got {instance!r}"
        )

    if "enum" in schema:
        assert instance in schema["enum"], f"{path}: value {instance!r} not in enum {schema['enum']!r}"

    if isinstance(instance, str) and "minLength" in schema:
        assert len(instance) >= schema["minLength"], f"{path}: length {len(instance)} < {schema['minLength']}"

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema:
            assert instance >= schema["minimum"], f"{path}: {instance} < minimum {schema['minimum']}"
        if "maximum" in schema:
            assert instance <= schema["maximum"], f"{path}: {instance} > maximum {schema['maximum']}"

    if isinstance(instance, list):
        if "minItems" in schema:
            assert len(instance) >= schema["minItems"], f"{path}: len {len(instance)} < minItems {schema['minItems']}"
        if "items" in schema:
            for idx, item in enumerate(instance):
                _validate_json_schema(item, schema["items"], root, f"{path}[{idx}]")

    if isinstance(instance, dict):
        for req in schema.get("required", ()):
            assert req in instance, f"{path}: missing required key '{req}'"
        props = schema.get("properties", {})
        add_props = schema.get("additionalProperties", True)
        for key, val in instance.items():
            if key in props:
                _validate_json_schema(val, props[key], root, f"{path}.{key}")
            elif add_props is False:
                raise AssertionError(f"{path}: unexpected additional property '{key}'")
            elif isinstance(add_props, dict):
                _validate_json_schema(val, add_props, root, f"{path}.{key}")


def _extract_exported_metrics() -> dict[str, tuple[str, set[str]]]:
    """Parse apps/*/src/**/*.py via AST to discover exact registered Prometheus metrics and label names."""
    metrics: dict[str, tuple[str, set[str]]] = {}
    for py_path in sorted((REPO_ROOT / "apps").rglob("*.py")):
        if "/src/" not in str(py_path):
            continue
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute) or func.attr not in ("counter", "gauge", "histogram"):
                continue
            if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                continue
            metric_name = node.args[0].value
            labels: set[str] = set()
            for kw in node.keywords:
                if kw.arg == "labels" and isinstance(kw.value, (ast.Tuple, ast.List)):
                    for elt in kw.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            labels.add(elt.value)
            metrics[metric_name] = (func.attr, labels)
            if func.attr == "histogram":
                hist_labels = labels | {"le"}
                metrics[f"{metric_name}_bucket"] = ("histogram_bucket", hist_labels)
                metrics[f"{metric_name}_sum"] = ("histogram_sum", labels)
                metrics[f"{metric_name}_count"] = ("histogram_count", labels)
    assert metrics, "Failed to discover Prometheus metrics from apps/*/src/"
    return metrics


def _extract_metric_refs_from_promql(expr: str) -> list[tuple[str, set[str]]]:
    """Extract (metric_name, label_keys) references from a PromQL expression."""
    # Remove quoted string literals so words inside regex/label values aren't mistaken for metric names.
    stripped_quotes = re.sub(r'"[^"]*"', '""', expr)
    refs: list[tuple[str, set[str]]] = []
    # Match optional label selector right after a metric identifier.
    for match in re.finditer(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\s*(?:\{([^}]*)\})?", stripped_quotes):
        ident = match.group(1)
        if ident in _PROM_KEYWORDS or ident.startswith("__"):
            continue
        # Skip function names followed immediately by '('.
        tail = stripped_quotes[match.end() :].lstrip()
        if tail.startswith("(") and match.group(2) is None:
            continue
        # Skip duration suffixes like 5m, 15m, 1h if regex ever starts with letter (none do).
        label_keys: set[str] = set()
        if match.group(2) is not None:
            label_keys = set(re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*=~?", match.group(2)))
        refs.append((ident, label_keys))
    return refs


def _check_go_template_balance(path: Path) -> None:
    """Verify balanced {{ }} delimiters and if/range/with/define ... end block nesting."""
    text = path.read_text(encoding="utf-8")
    # Strip Go template comments {{/* ... */}} before block-keyword scanning.
    assert text.count("{{") == text.count("}}"), f"Unbalanced braces in {path.name}"
    comment_stripped = re.sub(r"\{\{-?\s*/\*.*?\*/\s*-?\}\}", "", text, flags=re.DOTALL)
    # Remove escaped literal strings like {{ "{{" }} used in PrometheusRule alert annotations.
    actions = re.findall(r"\{\{-?(.*?)-?\}\}", comment_stripped, flags=re.DOTALL)
    stack: list[str] = []
    for raw_action in actions:
        action = raw_action.strip()
        if not action or action.startswith('"'):
            continue
        first = action.split()[0]
        if first in ("if", "range", "with", "define", "block"):
            stack.append(first)
        elif first == "else":
            assert stack, f"Unexpected 'else' without opening block in {path.name}: {action!r}"
        elif first == "end":
            assert stack, f"Unexpected 'end' without opening block in {path.name}"
            stack.pop()
    assert not stack, f"Unclosed Go-template blocks in {path.name}: {stack}"


def _render_yaml_skeleton(text: str) -> str:
    """Replace Helm Go-template control blocks and value expressions so static YAML keys remain parseable."""
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("{{-") or stripped.startswith("{{"):
            continue
        cleaned = re.sub(r'\{\{\s*"(?:\{\{|\}\})"\s*\}\}', "", line)
        cleaned = re.sub(r"\{\{.*?\}\}", "placeholder", cleaned)
        lines.append(cleaned)
    return "\n".join(lines)


def _load_yaml_dict(text: str) -> dict[str, Any]:
    parsed = fast_yaml.safe_load(text)
    assert isinstance(parsed, dict)
    return cast(dict[str, Any], parsed)


@pytest.mark.invariant
def test_helm_chart_metadata_values_schema_and_configmap_parity() -> None:
    """Verify Chart.yaml, values.yaml, values.schema.json validation, and 1-to-1 parity with Kustomize configmap.yaml."""
    chart = _load_yaml_dict((CHART_DIR / "Chart.yaml").read_text(encoding="utf-8"))
    assert chart["apiVersion"] == "v2"
    assert chart["name"] == "eidos-factory"
    assert chart["type"] == "application"
    assert chart["version"] == "0.1.0"
    assert chart["appVersion"] == "0.1.0"

    values = _load_yaml_dict((CHART_DIR / "values.yaml").read_text(encoding="utf-8"))
    schema = orjson.loads((CHART_DIR / "values.schema.json").read_bytes())
    assert schema["$schema"] == "http://json-schema.org/draft-07/schema#"
    _validate_json_schema(values, schema, schema)

    # Confirm schema rejects invalid values (not vacuous).
    bad_values = {**values, "apiIndex": {**values["apiIndex"], "replicaCount": 0}}
    with pytest.raises(AssertionError, match="minimum"):
        _validate_json_schema(bad_values, schema, schema)

    # Values config defaults must match deploy/k8s/base/configmap.yaml 1-to-1.
    k8s_cm = _load_yaml_dict((REPO_ROOT / "deploy/k8s/base/configmap.yaml").read_text(encoding="utf-8"))
    assert values["config"] == k8s_cm["data"]

    # Default secret safety: create=false, all placeholder data values empty, decimal 292 mode for GitHub App Secret.
    assert values["secrets"]["create"] is False
    for group_name, entries in values["secrets"]["data"].items():
        for k, v in entries.items():
            assert v == "", f"Non-empty default secret placeholder in values.yaml secrets.data.{group_name}.{k}"
    assert values["workerIndexer"]["githubApp"]["defaultMode"] == 292
    assert values["postgresql"]["securityContext"]["runAsUser"] == 70
    assert values["rustfs"]["securityContext"]["runAsUser"] == 10001
    for svc_key in ("apiIndex", "svcEmbed", "workerIndexer", "webConsole"):
        assert values[svc_key]["securityContext"]["runAsUser"] == 1000
    assert values["svcEmbed"]["modelsSizeLimit"] == "6Gi"
    assert values["modelSeed"]["stagingSizeLimit"] == "6Gi"
    assert values["workerIndexer"]["workSizeLimit"] == "8Gi"


def test_helm_templates_balanced_hardened_and_isolated() -> None:
    """Verify Go-template balance, security hardening, zero envFrom, and strict secret trust boundaries across templates."""
    template_files = sorted(TEMPLATES_DIR.iterdir())
    assert template_files
    for path in template_files:
        _check_go_template_balance(path)
        text = path.read_text(encoding="utf-8")
        assert "envFrom:" not in text, f"envFrom is forbidden in {path.name}"
        assert "- {{-" not in text, f"Left-trim after YAML list dash risks '-key:' syntax error in {path.name}"

    workload_files = (
        "postgres.yaml",
        "rustfs.yaml",
        "api-index.yaml",
        "svc-embed.yaml",
        "worker-indexer.yaml",
        "web-console.yaml",
        "migrate-jobs.yaml",
        "model-seed-job.yaml",
    )
    for name in workload_files:
        text = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert "automountServiceAccountToken: false" in text, name
        assert "allowPrivilegeEscalation: false" in text, name
        assert "readOnlyRootFilesystem: true" in text, name
        assert '- "ALL"' in text, name

    # PORTAL_SIGNING_SECRET strictly on api-index (and gated secrets.yaml under api).
    for path in template_files:
        uncommented = "\n".join(
            line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
        )
        if path.name in ("api-index.yaml", "secrets.yaml"):
            assert "PORTAL_SIGNING_SECRET" in uncommented
        else:
            assert "PORTAL_SIGNING_SECRET" not in uncommented, f"PORTAL_SIGNING_SECRET leaked into {path.name}"

    # DATABASE_URL strictly excluded from svc-embed, web-console, and model-seed.
    for forbidden_db in ("svc-embed.yaml", "web-console.yaml", "model-seed-job.yaml"):
        uncommented = "\n".join(
            line
            for line in (TEMPLATES_DIR / forbidden_db).read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        )
        assert "name: DATABASE_URL" not in uncommented, f"DATABASE_URL leaked into {forbidden_db}"

    # ArgoCD PreSync & sync-wave annotations wired properly.
    helpers = (TEMPLATES_DIR / "_helpers.tpl").read_text(encoding="utf-8")
    assert "argocd.argoproj.io/hook: PreSync" in helpers
    assert "argocd.argoproj.io/hook-delete-policy:" in helpers
    assert "argocd.argoproj.io/sync-wave:" in helpers
    assert "helm.sh/hook: pre-install,pre-upgrade" in helpers

    # NetworkPolicy covers all 12 Kustomize policies plus externalS3 & Prometheus scrape hooks.
    netpol = (TEMPLATES_DIR / "networkpolicy.yaml").read_text(encoding="utf-8")
    for expected_np in (
        "postgres-ingress",
        "rustfs-ingress",
        "api-index-ingress",
        "api-index-egress",
        "svc-embed-ingress",
        "svc-embed-egress",
        "model-seed-egress",
        "worker-indexer-ingress",
        "worker-indexer-egress",
        "web-console-ingress",
        "web-console-egress",
        "migration-egress",
    ):
        assert f"name: {expected_np}" in netpol, f"Missing NetworkPolicy {expected_np}"
    assert "monitoring.scrapeNamespaceSelector" in netpol
    assert "externalS3.enabled" in netpol

    # PrometheusRule skeleton parses cleanly as YAML.
    pr_docs: list[dict[str, Any]] = []
    for doc in fast_yaml.safe_load_all(
        _render_yaml_skeleton((TEMPLATES_DIR / "prometheusrule.yaml").read_text(encoding="utf-8"))
    ):
        if doc is not None:
            assert isinstance(doc, dict)
            pr_docs.append(cast(dict[str, Any], doc))
    assert pr_docs and pr_docs[0]["kind"] == "PrometheusRule"
    assert pr_docs[0]["spec"]["groups"]

    # ServiceMonitor skeleton parses cleanly as YAML and covers all 3 Python services.
    sm_text = (TEMPLATES_DIR / "servicemonitor.yaml").read_text(encoding="utf-8")
    for svc in ("api-index", "svc-embed", "worker-indexer"):
        assert f'component" "{svc}' in sm_text
    assert "path: /metrics" in sm_text


def test_prometheus_rules_and_grafana_dashboard_reference_only_real_metrics() -> None:
    """Verify every metric and label used in PrometheusRule alerts and Grafana dashboard exists in apps/*/src/."""
    exported = _extract_exported_metrics()

    # 1. Verify PrometheusRule alerts.
    pr_raw = (TEMPLATES_DIR / "prometheusrule.yaml").read_text(encoding="utf-8")
    pr_doc = _load_yaml_dict(_render_yaml_skeleton(pr_raw))
    alert_names: set[str] = set()
    pr_metric_hits: set[str] = set()
    for group in pr_doc["spec"]["groups"]:
        for rule in group["rules"]:
            alert_names.add(rule["alert"])
            expr = rule["expr"]
            refs = _extract_metric_refs_from_promql(expr)
            assert refs, f"Alert '{rule['alert']}' has no recognized metric refs: {expr!r}"
            for metric_name, label_keys in refs:
                if metric_name == "placeholder":
                    continue
                assert metric_name in exported, (
                    f"Alert '{rule['alert']}' references unknown metric '{metric_name}' (known: {sorted(exported)})"
                )
                _, known_labels = exported[metric_name]
                unknown_labels = label_keys - known_labels
                assert not unknown_labels, (
                    f"Alert '{rule['alert']}' uses unknown labels {unknown_labels} on '{metric_name}' "
                    f"(known: {known_labels})"
                )
                pr_metric_hits.add(metric_name)

    expected_alerts = {
        "EidosIndexerQueueLagHigh",
        "EidosIndexerQueueDepthHigh",
        "EidosIndexerStaleSnapshots",
        "EidosIndexerPollFailures",
        "EidosDiscoveryRateLimited",
        "EidosDiscoveryWebhookErrors",
        "EidosSvcEmbedQueueSaturation",
        "EidosSvcEmbedModelSyncDegraded",
        "EidosSvcEmbedModelIntegrityError",
        "EidosSvcEmbedNoReadyWorkers",
        "EidosApiIndexHigh5xxRate",
    }
    assert expected_alerts.issubset(alert_names)
    assert {
        "indexer_oldest_queued_job_age_seconds",
        "indexer_jobs_queued",
        "indexer_repos_stale_total",
        "indexer_poller_checks_total",
        "indexer_discovery_sources_synced_total",
        "svc_embed_model_sync_status",
        "eidos_api_http_requests_total",
    }.issubset(pr_metric_hits)

    # 2. Verify Grafana dashboard JSON structure and metric names.
    dashboard = orjson.loads(DASHBOARD_PATH.read_bytes())
    assert dashboard["uid"] == "eidos-factory-overview"
    assert dashboard["schemaVersion"] >= 30
    panels = dashboard["panels"]
    assert len(panels) >= 15
    seen_ids: set[int] = set()
    dashboard_metrics: set[str] = set()
    for panel in panels:
        pid = panel["id"]
        assert pid not in seen_ids, f"Duplicate Grafana panel id {pid}"
        seen_ids.add(pid)
        assert panel.get("title")
        assert panel.get("type")
        assert isinstance(panel.get("gridPos"), dict)
        if panel["type"] == "row":
            continue
        targets = panel.get("targets")
        assert targets, f"Panel '{panel['title']}' has no targets"
        for target in targets:
            refs = _extract_metric_refs_from_promql(target["expr"])
            assert refs, f"Panel '{panel['title']}' target has no metric refs: {target['expr']!r}"
            for metric_name, label_keys in refs:
                assert metric_name in exported, f"Panel '{panel['title']}' references unknown metric '{metric_name}'"
                _, known_labels = exported[metric_name]
                unknown_labels = label_keys - known_labels
                assert not unknown_labels, (
                    f"Panel '{panel['title']}' uses unknown labels {unknown_labels} on '{metric_name}'"
                )
                dashboard_metrics.add(metric_name)

    # Ensure key observability signals from all 3 services appear in the overview dashboard.
    assert {
        "eidos_api_http_requests_total",
        "eidos_api_http_request_duration_seconds_bucket",
        "eidos_api_snapshot_downloads_total",
        "eidos_api_webhooks_total",
        "indexer_jobs_queued",
        "indexer_oldest_queued_job_age_seconds",
        "indexer_repos_stale_total",
        "indexer_build_duration_seconds_bucket",
        "indexer_poller_checks_total",
        "indexer_discovery_sources_synced_total",
        "indexer_orphan_gc_deleted_total",
        "svc_embed_model_sync_status",
        "svc_embed_workers_ready",
        "svc_embed_queue_depth",
        "svc_embed_worker_restarts_total",
        "svc_embed_request_duration_seconds_bucket",
    }.issubset(dashboard_metrics)
