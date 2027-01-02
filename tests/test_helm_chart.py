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
LOGS_DASHBOARD_PATH = CHART_DIR / "dashboards" / "eidos-factory-logs.json"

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

    if "allOf" in schema:
        for idx, sub in enumerate(schema["allOf"]):
            _validate_json_schema(instance, sub, root, f"{path}[allOf:{idx}]")

    if "if" in schema:
        try:
            _validate_json_schema(instance, schema["if"], root, path)
            matched = True
        except AssertionError:
            matched = False
        if matched and "then" in schema:
            _validate_json_schema(instance, schema["then"], root, path)
        elif not matched and "else" in schema:
            _validate_json_schema(instance, schema["else"], root, path)

    if "oneOf" in schema:
        matches = 0
        errors: list[str] = []
        for sub in schema["oneOf"]:
            try:
                _validate_json_schema(instance, sub, root, path)
                matches += 1
            except AssertionError as exc:
                errors.append(str(exc))
        assert matches == 1, f"{path}: expected exactly 1 oneOf match, got {matches} (errors: {errors})"

    expected_type = schema.get("type")
    if expected_type is not None:
        allowed_types = expected_type if isinstance(expected_type, list) else [expected_type]
        type_ok = any(
            (
                (t == "object" and isinstance(instance, dict))
                or (t == "array" and isinstance(instance, list))
                or (t == "string" and isinstance(instance, str))
                or (t == "boolean" and isinstance(instance, bool))
                or (t == "integer" and isinstance(instance, int) and not isinstance(instance, bool))
                or (t == "number" and isinstance(instance, (int, float)) and not isinstance(instance, bool))
            )
            for t in allowed_types
        )
        assert type_ok, f"{path}: expected type {expected_type!r}, got {type(instance).__name__}"

    if "const" in schema:
        assert instance == schema["const"] and type(instance) is type(schema["const"]), (
            f"{path}: expected const {schema['const']!r}, got {instance!r}"
        )

    if "enum" in schema:
        assert instance in schema["enum"], f"{path}: value {instance!r} not in enum {schema['enum']!r}"

    if isinstance(instance, str):
        if "minLength" in schema:
            assert len(instance) >= schema["minLength"], f"{path}: length {len(instance)} < {schema['minLength']}"
        if "pattern" in schema:
            assert re.search(schema["pattern"], instance) is not None, (
                f"{path}: value {instance!r} does not match pattern {schema['pattern']!r}"
            )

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
        label_keys: set[str] = set()
        if match.group(2) is not None:
            label_keys = set(re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*=~?", match.group(2)))
        refs.append((ident, label_keys))
    return refs


def _check_go_template_balance(path: Path) -> None:
    """Verify balanced {{ }} delimiters and if/range/with/define ... end block nesting."""
    text = path.read_text(encoding="utf-8")
    assert text.count("{{") == text.count("}}"), f"Unbalanced braces in {path.name}"
    comment_stripped = re.sub(r"\{\{-?\s*/\*.*?\*/\s*-?\}\}", "", text, flags=re.DOTALL)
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


def _extract_helper_static_lines() -> dict[str, str]:
    """Build concrete static YAML snippets for key Helm helpers so duplicate keys across helpers are caught."""
    helpers_text = (TEMPLATES_DIR / "_helpers.tpl").read_text(encoding="utf-8")
    defs: dict[str, str] = {}
    for match in re.finditer(
        r'\{\{-?\s*define\s+"([^"]+)"\s*-?\}\}(.*?)\{\{-?\s*end\s*-?\}\}', helpers_text, re.DOTALL
    ):
        name, body = match.group(1), match.group(2)
        if name in (
            "eidos-factory.metadataLabels",
            "eidos-factory.labels",
            "eidos-factory.selectorLabels",
            "eidos-factory.dnsEgressRule",
            "eidos-factory.postgresEgressRule",
            "eidos-factory.publicHttpsEgressRule",
            "eidos-factory.externalS3EgressRule",
            "eidos-factory.commonAnnotations",
        ):
            defs[name] = body

    def _expand_body(body: str) -> str:
        # Resolve nested labels -> metadataLabels and externalS3 -> publicHttps.
        expanded = body.replace(
            '{{ include "eidos-factory.metadataLabels" . }}',
            defs["eidos-factory.metadataLabels"],
        )
        out_lines: list[str] = []
        for line in expanded.splitlines():
            s = line.lstrip()
            if s.startswith("{{-") or s.startswith("{{"):
                continue
            cleaned = re.sub(r"\{\{.*?\}\}", "placeholder", line)
            out_lines.append(cleaned)
        return "\n".join(out_lines)

    return {
        "eidos-factory.metadataLabels": _expand_body(defs["eidos-factory.metadataLabels"]),
        "eidos-factory.labels": _expand_body(defs["eidos-factory.labels"]),
        "eidos-factory.mergedLabels": (
            'app.kubernetes.io/instance: "placeholder"\n'
            'app.kubernetes.io/managed-by: "Helm"\n'
            'app.kubernetes.io/name: "eidos-factory"\n'
            'app.kubernetes.io/part-of: "eidos-factory"\n'
            'app.kubernetes.io/version: "0.1.0"\n'
            'helm.sh/chart: "eidos-factory-0.1.0"'
        ),
        "eidos-factory.selectorLabels": _expand_body(defs["eidos-factory.selectorLabels"]),
        "eidos-factory.commonAnnotations": "common.example/owner: platform",
        "eidos-factory.dnsEgressRule": (
            "- to:\n    - namespaceSelector: {}\n  ports:\n    - protocol: UDP\n      port: 53"
        ),
        "eidos-factory.postgresEgressRule": (
            "- to:\n"
            "    - podSelector:\n"
            "        matchLabels:\n"
            "          app.kubernetes.io/component: persistence\n"
            "  ports:\n"
            "    - protocol: TCP\n"
            "      port: 5432"
        ),
        "eidos-factory.publicHttpsEgressRule": (
            "- to:\n    - ipBlock:\n        cidr: 0.0.0.0/0\n  ports:\n    - protocol: TCP\n      port: 443"
        ),
        "eidos-factory.externalS3EgressRule": (
            "- to:\n    - ipBlock:\n        cidr: 10.30.0.0/16\n  ports:\n    - protocol: TCP\n      port: 443"
        ),
    }


def _render_yaml_skeleton(text: str, *, helper_map: dict[str, str] | None = None) -> str:
    """Expand key Helm helpers and strip Go-template control blocks so static YAML keys and duplicates are lintable."""
    helpers = helper_map or {}
    lines: list[str] = []
    # Track simple {{- else }} branches inside annotations/labels blocks so mutually exclusive branches
    # (e.g. if $hooks ... else ... end, or if $hasScrapeNs ... else if ... else ... end) don't emit twice.
    skip_stack: list[bool] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("{{-") or stripped.startswith("{{"):
            if re.match(r"\{\{-?\s*(if|with|range)\b", stripped):
                skip_stack.append(bool(skip_stack and skip_stack[-1]))
                continue
            if re.match(r"\{\{-?\s*else\b", stripped):
                if skip_stack:
                    skip_stack[-1] = True
                continue
            if re.match(r"\{\{-?\s*end\b", stripped):
                if skip_stack:
                    skip_stack.pop()
                continue
            if skip_stack and skip_stack[-1]:
                continue
            inc_match = re.match(r'\{\{-?\s*include\s+"([^"]+)"[^|]*\|\s*nindent\s+(\d+)\s*-?\}\}', stripped)
            if inc_match and inc_match.group(1) in helpers:
                pad = " " * int(inc_match.group(2))
                for h_line in helpers[inc_match.group(1)].splitlines():
                    lines.append(f"{pad}{h_line}")
                continue
            if re.match(r"\{\{-?\s*toYaml\b", stripped):
                continue
            continue
        if skip_stack and skip_stack[-1]:
            continue
        cleaned = re.sub(r'\{\{\s*"(?:\{\{|\}\})"\s*\}\}', "", line)
        cleaned = re.sub(r"\{\{.*?\}\}", "placeholder", cleaned)
        lines.append(cleaned)
    return "\n".join(lines)


def _check_no_duplicate_yaml_keys(yaml_text: str, label: str) -> None:
    """Strictly reject duplicate mapping keys using fast_yaml.lint (PyYAML SafeLoader equivalent)."""
    diags = fast_yaml.lint.lint(yaml_text)
    dups = [d for d in diags if d.code in ("duplicate-key", "key-duplicates")]
    assert not dups, f"Duplicate YAML keys detected in {label}: {[d.message for d in dups]}"
    # Also ensure every document parses cleanly as YAML.
    for doc in fast_yaml.safe_load_all(yaml_text):
        assert doc is None or isinstance(doc, dict), f"Expected mapping document in {label}"


def _load_yaml_dict(text: str) -> dict[str, Any]:
    parsed = fast_yaml.safe_load(text)
    assert isinstance(parsed, dict)
    return cast(dict[str, Any], parsed)


@pytest.mark.invariant
def test_helm_chart_metadata_values_schema_and_configmap_parity() -> None:
    """Verify Chart.yaml, values.yaml, values.schema.json validation, override matrix, and Kustomize parity."""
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

    # Override matrix validation (all valid production/CI overrides pass strict draft-07 schema).
    valid_overrides: list[dict[str, Any]] = [
        {
            **values,
            "externalS3": {
                **values["externalS3"],
                "enabled": True,
                "endpointUrl": "https://minio.internal:9443",
                "egressCIDRs": ["10.30.0.0/16"],
                "egressPort": 9443,
            },
            "rustfs": {**values["rustfs"], "enabled": False},
        },
        {
            **values,
            "postgresql": {
                **values["postgresql"],
                "enabled": False,
                "externalEgress": [
                    {"to": [{"ipBlock": {"cidr": "10.20.0.0/16"}}]},
                    {
                        "to": [{"namespaceSelector": {"matchLabels": {"name": "db"}}}],
                        "ports": [{"protocol": "TCP", "port": 5432}],
                    },
                ],
            },
        },
        {
            **values,
            "argocd": {**values["argocd"], "enabled": True, "migrationSyncWave": "-2", "modelSeedSyncWave": "-1"},
        },
        {
            **values,
            "secrets": {
                **values["secrets"],
                "create": True,
                "data": {
                    "db": {"POSTGRES_USER": "u", "POSTGRES_PASSWORD": "p", "DATABASE_URL": "postgresql://u:p@db/ef"},
                    "storage": {
                        "RUSTFS_ACCESS_KEY": "ak",
                        "RUSTFS_SECRET_KEY": "sk",
                        "S3_ACCESS_KEY_ID": "ak",
                        "S3_SECRET_ACCESS_KEY": "sk",
                    },
                    "api": {"ADMIN_API_TOKEN": "a", "EMBED_INTERNAL_TOKEN": "e"},
                    "embed": {"EMBED_INTERNAL_TOKEN": "e"},
                    "indexer": {"EMBED_INTERNAL_TOKEN": "e"},
                    "console": {"CONSOLE_SESSION_SECRET": "c"},
                },
            },
        },
        {**values, "ingress": {**values["ingress"], "enabled": True}},
        {
            **values,
            "monitoring": {
                **values["monitoring"],
                "vmServiceScrape": {**values["monitoring"]["vmServiceScrape"], "enabled": True},
                "vmRule": {**values["monitoring"]["vmRule"], "enabled": True},
                "vmLogsRule": {
                    **values["monitoring"]["vmLogsRule"],
                    "enabled": True,
                    "additionalLabels": {"app.kubernetes.io/component": "vmalert-logs"},
                },
                "grafanaDatasources": {
                    **values["monitoring"]["grafanaDatasources"],
                    "enabled": True,
                    "victoriaMetrics": {
                        **values["monitoring"]["grafanaDatasources"]["victoriaMetrics"],
                        "type": "victoriametrics-metrics-datasource",
                    },
                    "victoriaTraces": {
                        **values["monitoring"]["grafanaDatasources"]["victoriaTraces"],
                        "enabled": True,
                    },
                },
                "grafanaDashboard": {
                    **values["monitoring"]["grafanaDashboard"],
                    "enabled": True,
                    "includeLogsDashboard": True,
                },
                "serviceMonitor": {**values["monitoring"]["serviceMonitor"], "enabled": True},
                "prometheusRule": {**values["monitoring"]["prometheusRule"], "enabled": True},
            },
        },
        {**values, "apiIndex": {**values["apiIndex"], "pdb": {**values["apiIndex"]["pdb"], "minAvailable": "50%"}}},
        {**values, "apiIndex": {**values["apiIndex"], "image": {**values["apiIndex"]["image"], "tag": ""}}},
        {**values, "commonLabels": {"env": "prod", "tier": 1, "managed": True}},
    ]
    for override in valid_overrides:
        _validate_json_schema(override, schema, schema)

    # Validate values-victoriastack.yaml overlay deep-merges cleanly onto values.yaml.
    def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        merged = dict(base)
        for k, v in override.items():
            if isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k] = _deep_merge(merged[k], v)
            else:
                merged[k] = v
        return merged

    vs_overlay = _load_yaml_dict((CHART_DIR / "values-victoriastack.yaml").read_text(encoding="utf-8"))
    vs_merged = _deep_merge(values, vs_overlay)
    _validate_json_schema(vs_merged, schema, schema)
    vs_monitoring = vs_merged["monitoring"]
    assert vs_monitoring["vmServiceScrape"]["enabled"] is True
    assert vs_monitoring["vmRule"]["enabled"] is True
    assert vs_monitoring["vmLogsRule"]["enabled"] is False
    assert vs_monitoring["vmLogsRule"]["additionalLabels"] == {"eidos-factory.io/rule-type": "vlogs"}
    assert vs_monitoring["grafanaDatasources"]["enabled"] is False
    assert vs_monitoring["grafanaDashboard"]["enabled"] is True
    assert vs_monitoring["grafanaDashboard"]["includeLogsDashboard"] is True

    # Confirm schema rejects invalid values (not vacuous).
    with pytest.raises(AssertionError, match="minimum"):
        _validate_json_schema({**values, "apiIndex": {**values["apiIndex"], "replicaCount": 0}}, schema, schema)
    with pytest.raises(AssertionError, match="missing required key 'data'"):
        _validate_json_schema(
            {**values, "secrets": {"create": True, "existingSecrets": values["secrets"]["existingSecrets"]}},
            schema,
            schema,
        )
    with pytest.raises(AssertionError, match="unexpected additional property"):
        _validate_json_schema(
            {
                **values,
                "secrets": {
                    **values["secrets"],
                    "data": {**values["secrets"]["data"], "api": {"ADMIN_API_TOKEN": "x", "ROGUE_KEY": "y"}},
                },
            },
            schema,
            schema,
        )
    with pytest.raises(AssertionError, match="pattern"):
        _validate_json_schema({**values, "argocd": {**values["argocd"], "migrationSyncWave": "abc"}}, schema, schema)
    with pytest.raises(AssertionError, match="oneOf"):
        _validate_json_schema(
            {
                **values,
                "apiIndex": {**values["apiIndex"], "pdb": {**values["apiIndex"]["pdb"], "minAvailable": "150%"}},
            },
            schema,
            schema,
        )
    with pytest.raises(AssertionError, match="pattern"):
        _validate_json_schema(
            {
                **values,
                "monitoring": {
                    **values["monitoring"],
                    "grafanaDatasources": {
                        **values["monitoring"]["grafanaDatasources"],
                        "victoriaLogs": {
                            **values["monitoring"]["grafanaDatasources"]["victoriaLogs"],
                            "url": "ftp://vlsingle:9428",
                        },
                    },
                },
            },
            schema,
            schema,
        )
    with pytest.raises(AssertionError, match="enum"):
        _validate_json_schema(
            {
                **values,
                "monitoring": {
                    **values["monitoring"],
                    "grafanaDatasources": {
                        **values["monitoring"]["grafanaDatasources"],
                        "victoriaMetrics": {
                            **values["monitoring"]["grafanaDatasources"]["victoriaMetrics"],
                            "type": "invalid-ds",
                        },
                    },
                },
            },
            schema,
            schema,
        )
    with pytest.raises(AssertionError, match="minimum"):
        _validate_json_schema(
            {
                **values,
                "monitoring": {
                    **values["monitoring"],
                    "vmLogsRule": {
                        **values["monitoring"]["vmLogsRule"],
                        "thresholds": {"errorLogCount": 0},
                    },
                },
            },
            schema,
            schema,
        )

    # Values config defaults must match deploy/k8s/base/configmap.yaml 1-to-1 and omit orphaned keys.
    k8s_cm = _load_yaml_dict((REPO_ROOT / "deploy/k8s/base/configmap.yaml").read_text(encoding="utf-8"))
    assert values["config"] == k8s_cm["data"]
    assert "POSTGRES_HOST" not in values["config"]
    assert "POSTGRES_PORT" not in values["config"]
    assert "S3_PUBLIC_ENDPOINT_URL" not in values["config"]
    assert values["config"]["S3_AUTO_CREATE_BUCKET"] == "true"
    assert values["config"]["EMBED_BACKEND"] == "harrier"
    assert values["rustfs"]["image"]["tag"] == "1.1.0"
    assert values["svcEmbed"]["terminationGracePeriodSeconds"] == 45
    assert values["svcEmbed"]["preStopSleepSeconds"] == 5
    assert values["svcEmbed"]["startupProbe"]["failureThreshold"] >= 30
    assert values["migrations"]["activeDeadlineSeconds"] == 600
    assert values["migrations"]["ttlSecondsAfterFinished"] == 86400
    assert values["modelSeed"]["activeDeadlineSeconds"] == 1800
    assert values["modelSeed"]["ttlSecondsAfterFinished"] == 86400
    assert values["externalS3"]["autoCreateBucket"] == "false"
    assert "GITHUB_WEBHOOK_SECRET" not in values["secrets"]["data"]["indexer"]
    assert "GITLAB_WEBHOOK_TOKEN" not in values["secrets"]["data"]["indexer"]

    # Default fresh-install & secret safety checks.
    assert values["secrets"]["create"] is False
    assert values["migrations"]["helmHooks"]["enabled"] is False
    assert values["modelSeed"]["helmHooks"]["enabled"] is False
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
    """Verify Go-template balance, strict duplicate-key linting, security hardening, zero envFrom, and trust boundaries."""
    # Prove duplicate-key checker is non-vacuous.
    with pytest.raises(AssertionError, match="Duplicate YAML keys"):
        _check_no_duplicate_yaml_keys("a: 1\na: 2\n", "synthetic")

    helper_map = _extract_helper_static_lines()
    assert "app.kubernetes.io/instance" not in helper_map["eidos-factory.metadataLabels"]
    assert "app.kubernetes.io/instance" in helper_map["eidos-factory.labels"]
    assert "app.kubernetes.io/instance" in helper_map["eidos-factory.selectorLabels"]

    template_files = sorted(TEMPLATES_DIR.iterdir())
    assert template_files
    for path in template_files:
        _check_go_template_balance(path)
        text = path.read_text(encoding="utf-8")
        assert "envFrom:" not in text, f"envFrom is forbidden in {path.name}"
        assert "- {{-" not in text, f"Left-trim after YAML list dash risks '-key:' syntax error in {path.name}"
        if path.suffix == ".yaml":
            skeleton = _render_yaml_skeleton(text, helper_map=helper_map)
            _check_no_duplicate_yaml_keys(skeleton, path.name)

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
        assert "eidos-factory.metadataLabels" in text, name
        assert "eidos-factory.labels" not in text.split("HorizontalPodAutoscaler")[0].split("PodDisruptionBudget")[0], (
            f"Use eidos-factory.metadataLabels (not labels) alongside selectorLabels in {name}"
        )

    # HPA-managed Deployments guard spec.replicas and quote checksum/config.
    for hpa_tpl, key in (
        ("api-index.yaml", "apiIndex"),
        ("svc-embed.yaml", "svcEmbed"),
        ("worker-indexer.yaml", "workerIndexer"),
    ):
        text = (TEMPLATES_DIR / hpa_tpl).read_text(encoding="utf-8")
        assert f"{{{{- if not .Values.{key}.hpa.enabled }}}}" in text, hpa_tpl
        assert 'checksum/config: {{ include "eidos-factory.configChecksum" . | quote }}' in text, hpa_tpl
    assert 'checksum/config: {{ include "eidos-factory.configChecksum" . | quote }}' in (
        TEMPLATES_DIR / "web-console.yaml"
    ).read_text(encoding="utf-8")

    # svc-embed template guards Harrier S3 secrets without optional: true and includes C3 startupProbe + preStop.
    embed_tpl = (TEMPLATES_DIR / "svc-embed.yaml").read_text(encoding="utf-8")
    assert "startupProbe:" in embed_tpl
    assert "preStop:" in embed_tpl
    assert "terminationGracePeriodSeconds:" in embed_tpl
    assert '{{- if eq $embedBackend "harrier" }}' in embed_tpl
    harrier_s3_block = embed_tpl.split('{{- if eq $embedBackend "harrier" }}', 1)[1].split("{{- end }}", 1)[0]
    assert "key: S3_ACCESS_KEY_ID" in harrier_s3_block
    assert "key: S3_SECRET_ACCESS_KEY" in harrier_s3_block
    s3_key_chunk = harrier_s3_block.split("name: S3_SESSION_TOKEN", 1)[0]
    assert "optional: true" not in s3_key_chunk

    # Migrate and model-seed templates declare activeDeadlineSeconds and ttlSecondsAfterFinished.
    for job_tpl in ("migrate-jobs.yaml", "model-seed-job.yaml"):
        jt_text = (TEMPLATES_DIR / job_tpl).read_text(encoding="utf-8")
        assert "activeDeadlineSeconds:" in jt_text, job_tpl
        assert "ttlSecondsAfterFinished:" in jt_text, job_tpl

    # worker-indexer template omits webhook secrets (M20).
    wi_tpl = (TEMPLATES_DIR / "worker-indexer.yaml").read_text(encoding="utf-8")
    assert "GITHUB_WEBHOOK_SECRET" not in wi_tpl
    assert "GITLAB_WEBHOOK_TOKEN" not in wi_tpl

    # model-seed-job omits EMBED_SEED_STAGING_DIR when offline.enabled=true.
    ms_text = (TEMPLATES_DIR / "model-seed-job.yaml").read_text(encoding="utf-8")
    assert "{{- if not .Values.modelSeed.offline.enabled }}" in ms_text
    assert "EMBED_SEED_STAGING_DIR" in ms_text

    # NOTES.txt picks http:// vs https:// dynamically from tls lists.
    notes_text = (TEMPLATES_DIR / "NOTES.txt").read_text(encoding="utf-8")
    assert "http{{ if .Values.ingress.apiIndex.tls }}s{{ end }}://" in notes_text
    assert "http{{ if .Values.ingress.webConsole.tls }}s{{ end }}://" in notes_text

    # PORTAL_SIGNING_SECRET strictly on api-index (and gated secrets.yaml under api).
    for path in template_files:
        uncommented = "\n".join(
            line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
        )
        if path.name in ("api-index.yaml", "secrets.yaml"):
            assert "PORTAL_SIGNING_SECRET" in uncommented
        else:
            assert "PORTAL_SIGNING_SECRET" not in uncommented, f"PORTAL_SIGNING_SECRET leaked into {path.name}"

    # secrets.yaml enforces required mandatory keys and omits blank optional keys.
    secrets_text = (TEMPLATES_DIR / "secrets.yaml").read_text(encoding="utf-8")
    assert "required " in secrets_text
    assert "{{- with $api.PORTAL_SIGNING_SECRET }}" in secrets_text
    assert 'argocd.argoproj.io/sync-wave: "-3"' in secrets_text
    assert 'argocd.argoproj.io/sync-wave: "-3"' in (TEMPLATES_DIR / "configmap.yaml").read_text(encoding="utf-8")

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
    assert 'define "eidos-factory.postgresEgressRule"' in helpers
    assert 'define "eidos-factory.externalS3EgressRule"' in helpers

    # NetworkPolicy covers all 12 Kustomize policies plus conditional PG/RustFS gating & scraper selector guards.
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
    assert (
        "{{- if .Values.postgresql.enabled }}\napiVersion: networking.k8s.io/v1\nkind: NetworkPolicy\nmetadata:\n  name: postgres-ingress"
        in netpol
    )
    assert netpol.count("app.kubernetes.io/component: object-storage") >= 5
    assert "{{- if $bundledRustfs }}" in netpol
    assert "{{- if or .Values.networkPolicies.workerIndexerIngressFrom (not $hasScrapeSelector) }}" in netpol
    assert netpol.count("{{- if $hasScrapeSelector }}") == 3
    assert "eidos-factory.postgresEgressRule" in netpol
    assert "eidos-factory.externalS3EgressRule" in netpol

    # PrometheusRule skeleton parses cleanly as YAML.
    pr_docs: list[dict[str, Any]] = []
    for doc in fast_yaml.safe_load_all(
        _render_yaml_skeleton(
            (TEMPLATES_DIR / "prometheusrule.yaml").read_text(encoding="utf-8"), helper_map=helper_map
        )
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
    helper_map = _extract_helper_static_lines()

    # 1. Verify PrometheusRule alerts.
    pr_raw = (TEMPLATES_DIR / "prometheusrule.yaml").read_text(encoding="utf-8")
    pr_doc = _load_yaml_dict(_render_yaml_skeleton(pr_raw, helper_map=helper_map))
    alert_rules: dict[str, dict[str, Any]] = {}
    pr_metric_hits: set[str] = set()
    for group in pr_doc["spec"]["groups"]:
        for rule in group["rules"]:
            alert_rules[rule["alert"]] = rule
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
    assert expected_alerts.issubset(alert_rules)
    assert alert_rules["EidosSvcEmbedNoReadyWorkers"]["for"] == "5m"
    assert "/healthz|/readyz|/metrics" in alert_rules["EidosApiIndexHigh5xxRate"]["expr"]
    assert "humanizePercentage" in alert_rules["EidosApiIndexHigh5xxRate"]["annotations"]["description"]
    assert {
        "indexer_oldest_queued_job_age_seconds",
        "indexer_jobs_queued",
        "indexer_repos_stale_total",
        "indexer_poller_checks_total",
        "indexer_discovery_sources_synced_total",
        "svc_embed_model_sync_status",
        "eidos_api_http_requests_total",
    }.issubset(pr_metric_hits)

    # 2. Verify Grafana dashboard JSON structure, datasource variable, and metric names.
    dashboard = orjson.loads(DASHBOARD_PATH.read_bytes())
    assert dashboard["uid"] == "eidos-factory-overview"
    assert dashboard["schemaVersion"] >= 30
    assert dashboard["templating"]["list"][0]["current"]["value"] == "${DS_PROMETHEUS}"
    assert dashboard["__inputs"][0]["name"] == "DS_PROMETHEUS"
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
    _assert_no_overlapping_grid_positions(panels, DASHBOARD_PATH.name)


def _assert_no_overlapping_grid_positions(panels: list[dict[str, Any]], label: str) -> None:
    """Ensure Grafana panels do not overlap in the 24-column grid."""
    rects: list[tuple[int, int, int, int, int]] = []
    for panel in panels:
        gp = panel["gridPos"]
        x, y, w, h = int(gp["x"]), int(gp["y"]), int(gp["w"]), int(gp["h"])
        assert 0 <= x < 24 and w > 0 and x + w <= 24 and h > 0, f"{label}: invalid gridPos on panel {panel['id']}: {gp}"
        for oid, ox, oy, ow, oh in rects:
            overlaps_x = x < ox + ow and ox < x + w
            overlaps_y = y < oy + oh and oy < y + h
            assert not (overlaps_x and overlaps_y), f"{label}: panel {panel['id']} overlaps panel {oid}"
        rects.append((panel["id"], x, y, w, h))


def _extract_emitted_log_services() -> set[str]:
    """Extract exact service names passed to configure_json_logging(...) scoped per app directory."""
    app_constants: dict[str, dict[str, str]] = {}
    for py_path in sorted((REPO_ROOT / "apps").rglob("*.py")):
        if "/src/" not in str(py_path):
            continue
        app_name = py_path.relative_to(REPO_ROOT / "apps").parts[0]
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "SERVICE_NAME"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                app_constants.setdefault(app_name, {})[node.targets[0].id] = node.value.value

    services: set[str] = set()
    for py_path in sorted((REPO_ROOT / "apps").rglob("*.py")):
        if "/src/" not in str(py_path):
            continue
        app_name = py_path.relative_to(REPO_ROOT / "apps").parts[0]
        local_constants = app_constants.get(app_name, {})
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "configure_json_logging"
            ):
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    services.add(arg.value)
                elif isinstance(arg, ast.Name) and arg.id in local_constants:
                    services.add(local_constants[arg.id])
    assert services, "Failed to discover service names passed to configure_json_logging"
    return services


def _simulate_go_trim_render(
    text: str,
    conds: dict[str, bool],
    helper_map: dict[str, str],
) -> str:
    """Emulate Go text/template {{- / -}} whitespace trimming and simple boolean if/end branches."""
    tokens = re.split(r'(\{\{-?(?:"(?:\\.|[^"\\])*"|\}(?!\})|[^}])*?-?\}\})', text, flags=re.DOTALL)
    out: list[str] = []
    cond_stack: list[bool] = []
    pending_rtrim = False
    for tok in tokens:
        if tok.startswith("{{") and tok.endswith("}}"):
            left_trim = tok.startswith("{{-")
            right_trim = tok.endswith("-}}")
            body = tok[3 if left_trim else 2 : -(3 if right_trim else 2)].strip()
            active = all(cond_stack)
            if left_trim and active and out:
                out[-1] = out[-1].rstrip()
                while out and out[-1] == "":
                    out.pop()
                if out:
                    out[-1] = out[-1].rstrip()
            if body.startswith("if "):
                expr = body[3:].strip()
                cond_stack.append(conds.get(expr, True))
            elif body == "end":
                if cond_stack:
                    cond_stack.pop()
            elif body.startswith("with "):
                cond_stack.append(False)
            elif body.startswith("fail "):
                if active:
                    raise RuntimeError(body[5:].strip().strip('"'))
            elif active:
                if body.startswith('include "'):
                    inc_match = re.match(r'include\s+"([^"]+)"[^|]*\|\s*nindent\s+(\d+)', body)
                    if inc_match and inc_match.group(1) in helper_map:
                        pad = " " * int(inc_match.group(2))
                        out.append(
                            "\n" + "\n".join(f"{pad}{line}" for line in helper_map[inc_match.group(1)].splitlines())
                        )
                    elif "| nindent" not in body:
                        out.append("placeholder")
                elif body in ('"{{"', '"}}"'):
                    out.append(body.strip('"'))
                elif ":=" in body or body.startswith("toYaml "):
                    pass
                elif body.startswith("$") or body.startswith("."):
                    if "| quote" in body:
                        out.append('"placeholder"')
                    else:
                        out.append("placeholder")
                elif "default " in body:
                    out.append('"placeholder"')
            pending_rtrim = right_trim
        else:
            chunk = tok.lstrip() if pending_rtrim else tok
            pending_rtrim = False
            if all(cond_stack):
                out.append(chunk)
    return "".join(out)


def test_victoriastack_rules_and_logs_dashboard_reference_only_real_signals() -> None:
    """Verify VMServiceScrape, VMRule (metrics + vlogs), Grafana datasources, and VictoriaLogs dashboard."""
    exported = _extract_exported_metrics()
    log_services = _extract_emitted_log_services()
    assert log_services == {"eidos-factory-api-index", "eidos-factory-svc-embed", "eidos-factory-worker-indexer"}
    logging_src = (REPO_ROOT / "packages/factory-core/src/factory_core/observability/logging.py").read_text(
        encoding="utf-8"
    )
    for field in ('"timestamp"', '"level"', '"service"', '"logger"', '"message"'):
        assert field in logging_src, f"Missing JsonLogFormatter field {field}"

    helper_map = _extract_helper_static_lines()

    # 1. VMServiceScrape uses native VictoriaMetrics Operator CRD fields (relabelConfigs / metricRelabelConfigs).
    vs_raw = (TEMPLATES_DIR / "vmservicescrape.yaml").read_text(encoding="utf-8")
    assert "relabelings" not in vs_raw and "metricRelabelings" not in vs_raw
    assert "relabelConfigs" in vs_raw and "metricRelabelConfigs" in vs_raw
    assert "eidos-factory.mergedLabels" in vs_raw
    vs_docs = [
        cast(dict[str, Any], doc)
        for doc in fast_yaml.safe_load_all(_render_yaml_skeleton(vs_raw, helper_map=helper_map))
        if doc is not None
    ]
    assert len(vs_docs) == 3
    ports_by_svc: dict[str, str] = {}
    for doc in vs_docs:
        assert doc["apiVersion"] == "operator.victoriametrics.com/v1beta1"
        assert doc["kind"] == "VMServiceScrape"
        assert doc["spec"]["endpoints"][0]["path"] == "/metrics"
        match_labels = doc["spec"]["selector"]["matchLabels"]
        ports_by_svc[doc["metadata"]["name"]] = doc["spec"]["endpoints"][0]["port"]
        assert "app" in match_labels and "app.kubernetes.io/component" in match_labels
    assert ports_by_svc == {
        "placeholder-api-index": "http",
        "placeholder-svc-embed": "http",
        "placeholder-worker-indexer": "ops",
    }

    # 2. VMRule renders valid multi-doc YAML across ALL enabled combinations with exact Go {{- trimming.
    vr_raw = (TEMPLATES_DIR / "vmrule.yaml").read_text(encoding="utf-8")
    assert "eidos-factory.mergedLabels" in vr_raw
    for vm_on, vl_on, expected_count in ((True, True, 2), (True, False, 1), (False, True, 1)):
        rendered_vr = _simulate_go_trim_render(
            vr_raw,
            {
                ".Values.monitoring.vmRule.enabled": vm_on,
                ".Values.monitoring.vmLogsRule.enabled": vl_on,
                'eq (toString .Values.config.EMBED_ENABLED) "true"': True,
            },
            helper_map,
        )
        assert "---#" not in rendered_vr, f"Document separator glued to comment for ({vm_on}, {vl_on}): {rendered_vr!r}"
        parsed_vr = [cast(dict[str, Any], doc) for doc in fast_yaml.safe_load_all(rendered_vr) if doc is not None]
        assert len(parsed_vr) == expected_count, f"Expected {expected_count} VMRule docs for ({vm_on}, {vl_on})"

    vr_docs = [
        cast(dict[str, Any], doc)
        for doc in fast_yaml.safe_load_all(
            _simulate_go_trim_render(
                vr_raw,
                {
                    ".Values.monitoring.vmRule.enabled": True,
                    ".Values.monitoring.vmLogsRule.enabled": True,
                    'eq (toString .Values.config.EMBED_ENABLED) "true"': True,
                },
                helper_map,
            )
        )
        if doc is not None
    ]
    metrics_rule, logs_rule = vr_docs
    assert metrics_rule["apiVersion"] == "operator.victoriametrics.com/v1beta1"
    assert metrics_rule["kind"] == "VMRule"
    assert logs_rule["apiVersion"] == "operator.victoriametrics.com/v1beta1"
    assert logs_rule["kind"] == "VMRule"

    vm_alerts: dict[str, dict[str, Any]] = {}
    for group in metrics_rule["spec"]["groups"]:
        assert group["type"] == "prometheus", f"Explicit type: prometheus required on group {group['name']}"
        for rule in group["rules"]:
            vm_alerts[rule["alert"]] = rule
            refs = _extract_metric_refs_from_promql(rule["expr"])
            assert refs, f"VMRule alert '{rule['alert']}' has no recognized metric refs"
            for metric_name, label_keys in refs:
                if metric_name == "placeholder":
                    continue
                assert metric_name in exported, (
                    f"VMRule alert '{rule['alert']}' references unknown metric '{metric_name}'"
                )
                _, known_labels = exported[metric_name]
                unknown_labels = label_keys - known_labels
                assert not unknown_labels, (
                    f"VMRule alert '{rule['alert']}' uses unknown labels {unknown_labels} on '{metric_name}'"
                )

    expected_metric_alerts = {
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
    assert set(vm_alerts) == expected_metric_alerts
    assert vm_alerts["EidosSvcEmbedNoReadyWorkers"]["for"] == "5m"
    assert "/healthz|/readyz|/metrics" in vm_alerts["EidosApiIndexHigh5xxRate"]["expr"]
    assert "humanizePercentage" in vm_alerts["EidosApiIndexHigh5xxRate"]["annotations"]["description"]

    # Validate VictoriaLogs VMRule (explicit type: vlogs, no volatile row_*() calls, real services/phrases/levels).
    model_sync_src = (REPO_ROOT / "apps/svc-embed/src/svc_embed/services/model_sync.py").read_text(encoding="utf-8")
    portal_src = (REPO_ROOT / "apps/api-index/src/api_index/services/portal.py").read_text(encoding="utf-8")
    assert "_logger.error(warning)" in model_sync_src and "Model integrity verification failed" in model_sync_src
    assert "_logger.warning(" in portal_src and "ephemeral per-process portal signing key" in portal_src

    vlogs_alerts: dict[str, dict[str, Any]] = {}
    for group in logs_rule["spec"]["groups"]:
        assert group["type"] == "vlogs", f"Explicit type: vlogs required on group {group['name']}"
        for rule in group["rules"]:
            expr = rule["expr"]
            assert "row_any(" not in expr and "row_max(" not in expr and "row_min(" not in expr
            # VictoriaLogs vmalert automatically appends _time:<group_interval> and supports replay only without _time:.
            assert "_time:" not in expr
            assert "| stats" in expr and "| filter " in expr
            vlogs_alerts[rule["alert"]] = rule
            for svc_match in re.findall(r'service:"([^"]+)"', expr):
                assert svc_match in log_services, f"Unknown service '{svc_match}' in {rule['alert']}"
            for in_match in re.findall(r"service:in\(([^)]+)\)", expr):
                for svc_item in re.findall(r'"([^"]+)"', in_match):
                    assert svc_item in log_services, f"Unknown service '{svc_item}' in {rule['alert']}"
    assert set(vlogs_alerts) == {
        "EidosServiceErrorLogSpike",
        "EidosModelIntegrityLogDetected",
        "EidosPortalEphemeralSigningKey",
    }
    assert "service" not in vlogs_alerts["EidosModelIntegrityLogDetected"]["labels"]
    assert "service" not in vlogs_alerts["EidosPortalEphemeralSigningKey"]["labels"]

    # 3. Grafana datasources ConfigMap guards empty list, rejects dual defaults, and parses nested YAML directly.
    ds_raw = (TEMPLATES_DIR / "grafana-datasources-configmap.yaml").read_text(encoding="utf-8")
    assert "eidos-factory.mergedLabels" in ds_raw
    empty_ds = _simulate_go_trim_render(
        ds_raw,
        {
            "and $ds.enabled (or $ds.victoriaMetrics.enabled $ds.victoriaLogs.enabled $ds.victoriaTraces.enabled)": False,
        },
        helper_map,
    )
    assert empty_ds.strip() == "", "ConfigMap must be omitted when all 3 datasources are disabled"

    with pytest.raises(
        RuntimeError, match=re.escape("at most one of victoriaMetrics.isDefault and victoriaLogs.isDefault")
    ):
        _simulate_go_trim_render(
            ds_raw,
            {
                "and $ds.enabled (or $ds.victoriaMetrics.enabled $ds.victoriaLogs.enabled $ds.victoriaTraces.enabled)": True,
                "and $ds.victoriaMetrics.enabled $ds.victoriaMetrics.isDefault $ds.victoriaLogs.enabled $ds.victoriaLogs.isDefault": True,
            },
            helper_map,
        )

    for vm_d, vl_d, vt_d, expected_types in (
        (True, True, True, ["placeholder", "victoriametrics-logs-datasource", "jaeger"]),
        (True, False, False, ["placeholder"]),
        (False, True, False, ["victoriametrics-logs-datasource"]),
    ):
        rendered_ds = _simulate_go_trim_render(
            ds_raw,
            {
                "and $ds.enabled (or $ds.victoriaMetrics.enabled $ds.victoriaLogs.enabled $ds.victoriaTraces.enabled)": True,
                "and $ds.victoriaMetrics.enabled $ds.victoriaMetrics.isDefault $ds.victoriaLogs.enabled $ds.victoriaLogs.isDefault": False,
                "$ds.victoriaMetrics.enabled": vm_d,
                "$ds.victoriaLogs.enabled": vl_d,
                "$ds.victoriaTraces.enabled": vt_d,
            },
            helper_map,
        )
        ds_doc = _load_yaml_dict(rendered_ds)
        assert ds_doc["kind"] == "ConfigMap"
        embedded_ds = _load_yaml_dict(ds_doc["data"]["eidos-factory-victoriastack.yaml"])
        assert embedded_ds["apiVersion"] == 1
        assert [d["type"] for d in embedded_ds["datasources"]] == expected_types

    # 4. Grafana VictoriaLogs dashboard JSON structure, variable expansion safety, LogsQL shape, and size limit.
    logs_dashboard = orjson.loads(LOGS_DASHBOARD_PATH.read_bytes())
    assert logs_dashboard["uid"] == "eidos-factory-logs"
    assert logs_dashboard["schemaVersion"] >= 30
    assert logs_dashboard["__inputs"][0]["name"] == "DS_VICTORIALOGS"
    assert logs_dashboard["__inputs"][0]["pluginId"] == "victoriametrics-logs-datasource"
    svc_var = logs_dashboard["templating"]["list"][1]
    assert "allValue" not in svc_var, "Comma-joined allValue breaks ${service:doublequote} in LogsQL service:in(...)"
    assert set(svc_var["query"].split(",")) == log_services
    assert logs_dashboard["panels"]
    seen_ids: set[int] = set()
    for panel in logs_dashboard["panels"]:
        pid = panel["id"]
        assert pid not in seen_ids, f"Duplicate VictoriaLogs panel id {pid}"
        seen_ids.add(pid)
        if panel["type"] == "row":
            continue
        assert panel["datasource"]["type"] == "victoriametrics-logs-datasource"
        for target in panel["targets"]:
            assert target["queryType"] in ("stats", "statsRange", "instant")
            if panel["type"] == "logs":
                assert target["queryType"] == "instant"
                assert "| stats" not in target["expr"]
            elif panel["type"] == "timeseries":
                assert target["queryType"] == "statsRange"
                assert "| stats" in target["expr"]
            else:
                assert target["queryType"] == "stats"
                assert "| stats" in target["expr"]
            for svc_match in re.findall(r'service:"([^"]+)"', target["expr"]):
                assert svc_match in log_services
            for in_match in re.findall(r"service:in\(([^)]+)\)", target["expr"]):
                for svc_item in re.findall(r'"([^"]+)"', in_match):
                    assert svc_item in log_services
    _assert_no_overlapping_grid_positions(logs_dashboard["panels"], LOGS_DASHBOARD_PATH.name)

    # Combined ConfigMap payload stays well below Kubernetes' 1 MiB limit.
    assert DASHBOARD_PATH.stat().st_size + LOGS_DASHBOARD_PATH.stat().st_size < 512 * 1024

    # Dashboard ConfigMap bundles overview always and logs dashboard conditionally.
    cm_tpl = (TEMPLATES_DIR / "grafana-dashboard-configmap.yaml").read_text(encoding="utf-8")
    assert "eidos-factory.mergedLabels" in cm_tpl
    cm_with_logs = _simulate_go_trim_render(
        cm_tpl,
        {
            ".Values.monitoring.grafanaDashboard.enabled": True,
            ".Values.monitoring.grafanaDashboard.folder": False,
            ".Values.monitoring.grafanaDashboard.includeLogsDashboard": True,
        },
        helper_map,
    )
    assert "eidos-factory-overview.json:" in cm_with_logs and "eidos-factory-logs.json:" in cm_with_logs
    cm_without_logs = _simulate_go_trim_render(
        cm_tpl,
        {
            ".Values.monitoring.grafanaDashboard.enabled": True,
            ".Values.monitoring.grafanaDashboard.folder": False,
            ".Values.monitoring.grafanaDashboard.includeLogsDashboard": False,
        },
        helper_map,
    )
    assert "eidos-factory-overview.json:" in cm_without_logs and "eidos-factory-logs.json:" not in cm_without_logs
