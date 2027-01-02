"""Invariant tests for POL-SECURITY-SCOPE trust boundaries and operator-vs-API secret isolation."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import fast_yaml
import pytest

from api_index.config.settings import load_api_index_settings_from_env
from factory_core.security.guards import (
    DEFAULT_FORBIDDEN_SECRET_ENVS,
    FORBIDDEN_SECRET_ENV_PREFIXES,
    redact_secret,
    validate_secret_env_ref,
)
from factory_core.storage.s3 import S3Config
from factory_core.storage.sigv4 import SigV4Credentials
from svc_embed.config.settings import load_svc_embed_settings
from worker_indexer.config.settings import load_worker_config_from_env

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_yaml_docs(path: Path) -> list[dict[str, Any]]:
    raw = fast_yaml.safe_load_all(path.read_text(encoding="utf-8"))
    return [cast(dict[str, Any], doc) for doc in raw if isinstance(doc, dict)]


def _parse_frontmatter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path} missing YAML frontmatter"
    end = text.index("\n---\n", 4)
    parsed = fast_yaml.safe_load(text[4:end])
    assert isinstance(parsed, dict)
    return cast(dict[str, Any], parsed)


def _extract_k8s_secret_refs(doc: dict[str, Any]) -> set[str]:
    """Collect every Kubernetes Secret name referenced via env, envFrom, or volumes in a Deployment/Job spec."""
    secret_names: set[str] = set()
    pod_spec = doc.get("spec", {}).get("template", {}).get("spec", {})
    if not isinstance(pod_spec, dict):
        return secret_names
    for container in [*pod_spec.get("initContainers", []), *pod_spec.get("containers", [])]:
        if not isinstance(container, dict):
            continue
        for env_entry in container.get("env", []):
            if not isinstance(env_entry, dict):
                continue
            ref = env_entry.get("valueFrom", {}).get("secretKeyRef", {})
            if isinstance(ref, dict) and isinstance(ref.get("name"), str):
                secret_names.add(ref["name"])
        for env_from in container.get("envFrom", []):
            if not isinstance(env_from, dict):
                continue
            ref = env_from.get("secretRef", {})
            if isinstance(ref, dict) and isinstance(ref.get("name"), str):
                secret_names.add(ref["name"])
    for volume in pod_spec.get("volumes", []):
        if not isinstance(volume, dict):
            continue
        sec = volume.get("secret", {})
        if isinstance(sec, dict) and isinstance(sec.get("secretName"), str):
            secret_names.add(sec["secretName"])
    return secret_names


def _netpol_peer_components(rules: list[dict[str, Any]], direction_key: str) -> set[str]:
    components: set[str] = set()
    for rule in rules:
        for peer in rule.get(direction_key, []):
            if not isinstance(peer, dict):
                continue
            labels = peer.get("podSelector", {}).get("matchLabels", {})
            if isinstance(labels, dict) and isinstance(labels.get("app.kubernetes.io/component"), str):
                components.add(labels["app.kubernetes.io/component"])
    return components


def _netpol_ports(rules: list[dict[str, Any]]) -> set[int]:
    ports: set[int] = set()
    for rule in rules:
        for entry in rule.get("ports", []):
            if isinstance(entry, dict) and isinstance(entry.get("port"), int):
                ports.add(entry["port"])
    return ports


@pytest.mark.invariant
def test_security_scope_trust_boundaries() -> None:
    """Verify INV-POL-SECURITY-SCOPE-TRUST-BOUNDARIES: operator control-plane secrets cannot be selected via API refs, stay redacted across all settings/storage models, stay container-partitioned in Compose and K8s manifests with NetworkPolicy peer/port isolation, and POL-SECURITY-SCOPE is wired across all active capabilities."""
    # 1. Operator control-plane, cloud, and proxy env vars remain strictly blocked from API-supplied secret-env refs.
    assert "EMBED_UPSTREAM_API_KEY" in DEFAULT_FORBIDDEN_SECRET_ENVS
    for required_prefix in (
        "EMBED_",
        "AWS_",
        "GOOGLE_",
        "AZURE_",
        "PG",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "API_INDEX_",
        "CONSOLE_",
        "ADMIN_",
    ):
        assert required_prefix in FORBIDDEN_SECRET_ENV_PREFIXES
    control_plane_env_vars = (
        "DATABASE_URL",
        "ADMIN_API_TOKEN",
        "ADMIN_BOOTSTRAP_KEY",
        "EMBED_INTERNAL_TOKEN",
        "EMBED_UPSTREAM_API_KEY",
        "EMBED_SERVICE_URL",
        "CONSOLE_SESSION_SECRET",
        "CONSOLE_PUBLIC_ORIGIN",
        "API_INDEX_TRUST_PROXY_HEADERS",
        "PORTAL_SIGNING_SECRET",
        "S3_SECRET_ACCESS_KEY",
        "RUSTFS_SECRET_KEY",
        "POSTGRES_PASSWORD",
        "PGPASSWORD",
        "AWS_SECRET_ACCESS_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "AZURE_CLIENT_SECRET",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "EIDOS_INDEX_REMOTE_TOKEN",
        "INDEXER_WORK_DIR",
        "KUBERNETES_SERVICE_HOST",
    )
    for var_name in control_plane_env_vars:
        with pytest.raises(ValueError, match="forbidden"):
            validate_secret_env_ref(var_name, label="token_env", allowed_envs={var_name, "GITHUB_TOKEN"})

    # 2. Operator secrets stay redacted from repr() across ALL service settings and storage models.
    db_secret = "postgresql+psycopg://eidos:super_secret_pg_pw@postgres:5432/eidos"
    admin_secret = "eidos_ak_bootstrap_super_secret_001"
    portal_secret = "portal_hmac_signing_secret_value_002"
    internal_tok = "eidos_internal_super_secret_token_42"
    upstream_key = "sk-live-upstream-key-999+/%="
    s3_secret = "rustfs_s3_secret_key_value_003"
    s3_session = "aws_session_token_secret_004"

    embed_settings = load_svc_embed_settings(
        {
            "EMBED_INTERNAL_TOKEN": internal_tok,
            "EMBED_BACKEND": "openai_compat",
            "EMBED_UPSTREAM_URL": "https://api.openai.com/v1/embeddings",
            "EMBED_UPSTREAM_MODEL": "text-embedding-3-small",
            "EMBED_UPSTREAM_API_KEY": upstream_key,
        }
    )
    assert internal_tok not in repr(embed_settings)
    assert upstream_key not in repr(embed_settings)
    assert embed_settings.model_config.get("hide_input_in_errors") is True

    api_settings = load_api_index_settings_from_env(
        {
            "DATABASE_URL": db_secret,
            "ADMIN_API_TOKEN": admin_secret,
            "PORTAL_SIGNING_SECRET": portal_secret,
            "EMBED_INTERNAL_TOKEN": internal_tok,
        }
    )
    api_repr = repr(api_settings)
    for secret in (db_secret, admin_secret, portal_secret, internal_tok):
        assert secret not in api_repr
    assert api_settings.model_config.get("hide_input_in_errors") is True

    worker_settings = load_worker_config_from_env(
        {
            "INDEXER_WORK_DIR": "/tmp/worker-test",
            "EMBED_INTERNAL_TOKEN": internal_tok,
        }
    )
    assert internal_tok not in repr(worker_settings)
    assert worker_settings.model_config.get("hide_input_in_errors") is True

    s3_cfg = S3Config(
        endpoint_url="http://rustfs:9000",
        bucket="eidos-snapshots",
        access_key_id="AKIAEXAMPLE",
        secret_access_key=s3_secret,
        session_token=s3_session,
    )
    assert s3_secret not in repr(s3_cfg)
    assert s3_session not in repr(s3_cfg)

    sigv4_creds = SigV4Credentials(
        access_key_id="AKIAEXAMPLE",
        secret_access_key=s3_secret,
        session_token=s3_session,
    )
    assert s3_secret not in repr(sigv4_creds)
    assert s3_session not in repr(sigv4_creds)

    scrubbed = redact_secret(f"failed with {upstream_key}", upstream_key)
    assert upstream_key not in scrubbed

    # 3. Compose keeps operator secrets partitioned to their owning services (including jobs).
    compose_raw = fast_yaml.safe_load(
        (REPO_ROOT / "deploy/compose/docker-compose.apps.yml").read_text(encoding="utf-8")
    )
    assert isinstance(compose_raw, dict)
    compose_data = cast(dict[str, Any], compose_raw)
    services = cast(dict[str, dict[str, Any]], compose_data["services"])
    assert isinstance(services, dict)

    def _service_env_blob(service_name: str) -> str:
        env_block = services[service_name].get("environment", {})
        if isinstance(env_block, dict):
            return "\n".join(f"{k}={v}" for k, v in env_block.items())
        if isinstance(env_block, list):
            return "\n".join(str(item) for item in env_block)
        return ""

    for svc_name in ("svc-embed", "web-console", "model-seed"):
        assert "DATABASE_URL" not in _service_env_blob(svc_name)
    for svc_name in (
        "api-index",
        "worker-indexer",
        "web-console",
        "model-seed",
        "migrate-api-index",
        "migrate-worker-indexer",
    ):
        assert "EMBED_UPSTREAM_API_KEY" not in _service_env_blob(svc_name)
    for svc_name in (
        "svc-embed",
        "worker-indexer",
        "web-console",
        "model-seed",
        "migrate-api-index",
        "migrate-worker-indexer",
    ):
        assert "PORTAL_SIGNING_SECRET" not in _service_env_blob(svc_name)
        assert "ADMIN_API_TOKEN" not in _service_env_blob(svc_name)
    for svc_name in ("web-console", "model-seed", "migrate-api-index", "migrate-worker-indexer"):
        assert "EMBED_INTERNAL_TOKEN" not in _service_env_blob(svc_name)
    for svc_name in (
        "api-index",
        "svc-embed",
        "worker-indexer",
        "model-seed",
        "migrate-api-index",
        "migrate-worker-indexer",
    ):
        assert "CONSOLE_SESSION_SECRET" not in _service_env_blob(svc_name)
    assert "S3_SECRET_ACCESS_KEY" not in _service_env_blob("web-console")
    # M20: webhook verification secrets belong strictly on api-index, never worker-indexer.
    assert "GITHUB_WEBHOOK_SECRET" not in _service_env_blob("worker-indexer")
    assert "GITLAB_WEBHOOK_TOKEN" not in _service_env_blob("worker-indexer")

    # 4. Kubernetes manifests partition secret mounts strictly to owning workloads.
    k8s_workload_secrets: dict[str, set[str]] = {}
    for rel_manifest in (
        "deploy/k8s/base/api-index.yaml",
        "deploy/k8s/base/svc-embed.yaml",
        "deploy/k8s/base/worker-indexer.yaml",
        "deploy/k8s/base/web-console.yaml",
        "deploy/k8s/base/model-seed-job.yaml",
        "deploy/k8s/base/migrate-job.yaml",
    ):
        for doc in _load_yaml_docs(REPO_ROOT / rel_manifest):
            if doc.get("kind") in ("Deployment", "Job"):
                workload_name = str(doc.get("metadata", {}).get("name", ""))
                k8s_workload_secrets[workload_name] = _extract_k8s_secret_refs(doc)

    assert "eidos-factory-db-secrets" not in k8s_workload_secrets["svc-embed"]
    assert "eidos-factory-db-secrets" not in k8s_workload_secrets["web-console"]
    assert "eidos-factory-db-secrets" not in k8s_workload_secrets["eidos-factory-model-seed"]
    assert "eidos-factory-storage-secrets" not in k8s_workload_secrets["web-console"]
    assert "eidos-factory-api-secrets" in k8s_workload_secrets["api-index"]
    migrate_jobs = ("eidos-factory-migrate-api-index", "eidos-factory-migrate-worker-indexer")
    for job_name in migrate_jobs:
        assert job_name in k8s_workload_secrets
    for non_api in ("svc-embed", "worker-indexer", "web-console", "eidos-factory-model-seed", *migrate_jobs):
        assert "eidos-factory-api-secrets" not in k8s_workload_secrets[non_api]
    for non_embed in ("api-index", "worker-indexer", "web-console", "eidos-factory-model-seed", *migrate_jobs):
        assert "eidos-factory-embed-secrets" not in k8s_workload_secrets[non_embed]
    for non_indexer in ("api-index", "svc-embed", "web-console", "eidos-factory-model-seed", *migrate_jobs):
        assert "eidos-factory-indexer-secrets" not in k8s_workload_secrets[non_indexer]
        assert "eidos-factory-github-app-secrets" not in k8s_workload_secrets[non_indexer]
    for non_console in ("api-index", "svc-embed", "worker-indexer", "eidos-factory-model-seed", *migrate_jobs):
        assert "eidos-factory-console-secrets" not in k8s_workload_secrets[non_console]

    # 5. Kubernetes NetworkPolicies enforce peer and port isolation on internal services.
    netpol_by_name = {
        str(doc.get("metadata", {}).get("name")): doc
        for doc in _load_yaml_docs(REPO_ROOT / "deploy/k8s/base/networkpolicy.yaml")
        if doc.get("kind") == "NetworkPolicy"
    }
    assert {
        "postgres-ingress",
        "rustfs-ingress",
        "svc-embed-ingress",
        "svc-embed-egress",
        "worker-indexer-ingress",
        "web-console-egress",
    } <= set(netpol_by_name)

    pg_ingress = netpol_by_name["postgres-ingress"]["spec"].get("ingress", [])
    assert _netpol_peer_components(pg_ingress, "from") == {"api-index", "worker-indexer", "migration"}
    assert _netpol_ports(pg_ingress) == {5432}

    embed_ingress = netpol_by_name["svc-embed-ingress"]["spec"].get("ingress", [])
    assert _netpol_peer_components(embed_ingress, "from") == {"api-index", "worker-indexer"}
    assert _netpol_ports(embed_ingress) == {8082}

    wi_ingress = netpol_by_name["worker-indexer-ingress"]["spec"].get("ingress", [])
    assert _netpol_ports(wi_ingress) == {8083}
    wi_peers = [peer for rule in wi_ingress for peer in rule.get("from", [])]
    assert wi_peers and all(peer != {} for peer in wi_peers)

    embed_egress = netpol_by_name["svc-embed-egress"]["spec"].get("egress", [])
    assert 5432 not in _netpol_ports(embed_egress)
    assert _netpol_ports(embed_egress) <= {53, 5353, 9000}

    console_egress = netpol_by_name["web-console-egress"]["spec"].get("egress", [])
    assert _netpol_peer_components(console_egress, "to") == {"api-index"}
    assert _netpol_ports(console_egress) <= {53, 5353, 8081}

    # 6. POL-SECURITY-SCOPE exists and is bound on every active capability so eidos context propagates it everywhere.
    policy_path = REPO_ROOT / "eidos/policies/security-scope.md"
    assert policy_path.is_file()
    policy_fm = _parse_frontmatter(policy_path)
    assert policy_fm["id"] == "POL-SECURITY-SCOPE"
    assert policy_fm["status"] == "active"
    assert policy_fm["category"] == "security"

    capability_files = sorted((REPO_ROOT / "eidos/domains").glob("*/capabilities/*.md"))
    assert len(capability_files) >= 4
    for cap_file in capability_files:
        cap_fm = _parse_frontmatter(cap_file)
        if cap_fm.get("status") != "active":
            continue
        cap_policies = cap_fm.get("business", {}).get("policies", [])
        assert "eidos/policies/security-scope.md" in cap_policies, (
            f"Active capability {cap_file.relative_to(REPO_ROOT)} must bind eidos/policies/security-scope.md"
        )
