"""Static structural and security checks on Dockerfiles, Compose, and Kustomize manifests."""

from __future__ import annotations

from pathlib import Path

import fast_yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_compose_and_kustomize_manifests_valid_and_isolated() -> None:
    """Ensure Dockerfiles, Compose, and K8s YAML enforce non-root UIDs, secret separation, and network isolation."""
    # Both Dockerfiles use Python 3.14, numeric UID 1000:1000, and pin eidos-ai before installing tools as non-root.
    for df_name in ("docker/Dockerfile", "docker/Dockerfile.control-plane"):
        df_text = (REPO_ROOT / df_name).read_text(encoding="utf-8")
        assert "FROM python:3.14-slim-bookworm" in df_text
        assert "USER 1000:1000" in df_text
        assert "eidos-ai==1.2.0" in df_text
        assert df_text.index("USER 1000:1000") < df_text.index("uv tool install eidos-ai==1.2.0")
    assert "alembic.ini" in (REPO_ROOT / "docker/Dockerfile.control-plane").read_text(encoding="utf-8")

    deploy_dir = REPO_ROOT / "deploy"
    yaml_files = sorted(deploy_dir.rglob("*.yaml")) + sorted(deploy_dir.rglob("*.yml"))
    assert yaml_files

    from typing import Any

    parsed: dict[str, list[dict[Any, Any]]] = {}
    for path in yaml_files:
        raw_docs = [doc for doc in fast_yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc is not None]
        assert raw_docs, f"Empty YAML manifest: {path}"
        docs: list[dict[Any, Any]] = []
        for doc in raw_docs:
            assert isinstance(doc, dict), f"Non-mapping YAML document in {path}"
            docs.append(doc)
        parsed[str(path.relative_to(REPO_ROOT))] = docs

    # Worker PodTemplate uses numeric runAsUser and never mounts control-plane secrets.
    worker_spec = parsed["deploy/k8s/base/worker-sandbox-template.yaml"][0]["template"]["spec"]
    assert worker_spec["automountServiceAccountToken"] is False
    assert worker_spec["securityContext"]["runAsNonRoot"] is True
    assert worker_spec["securityContext"]["runAsUser"] == 1000
    worker_container = worker_spec["containers"][0]
    assert [item["secretRef"]["name"] for item in worker_container["envFrom"]] == ["eidos-factory-worker-secrets"]
    assert worker_container["securityContext"]["readOnlyRootFilesystem"] is True
    assert worker_container["securityContext"]["capabilities"]["drop"] == ["ALL"]

    # intake uses least-privilege secretKeyRef env vars (no Forge write tokens) and numeric UID.
    intake_spec = parsed["deploy/k8s/base/intake.yaml"][1]["spec"]["template"]["spec"]
    assert intake_spec["securityContext"]["runAsUser"] == 1000
    intake_env_names = {entry["name"] for entry in intake_spec["containers"][0]["env"]}
    assert "GITHUB_TOKEN" not in intake_env_names and "GITLAB_TOKEN" not in intake_env_names
    assert {"DATABASE_URL", "FACTORY_API_TOKEN", "GITHUB_WEBHOOK_SECRET", "GITLAB_WEBHOOK_TOKEN"} <= intake_env_names
    assert "envFrom" not in intake_spec["containers"][0]

    # index-service clones repo safely via initContainer and mounts writable repo-mirror.
    idx_spec = parsed["deploy/k8s/base/index-service.yaml"][1]["spec"]["template"]["spec"]
    assert idx_spec["securityContext"]["runAsUser"] == 1000
    assert "envFrom" not in idx_spec["containers"][0]
    clone_cmd = " ".join(idx_spec["initContainers"][0]["command"])
    assert "protocol.ext.allow=never" in clone_cmd and "protocol.file.allow=never" in clone_cmd
    assert '-- "$REPO_CLONE_URL"' in clone_cmd
    assert "https://*)" in clone_cmd
    repo_mount = next(m for m in idx_spec["containers"][0]["volumeMounts"] if m["name"] == "repo-mirror")
    assert repo_mount.get("readOnly") is not True

    # All four K8s workloads disable SA token automount and declare CPU/memory limits.
    for manifest in ("intake.yaml", "index-service.yaml", "postgres.yaml", "temporal.yaml"):
        spec = parsed[f"deploy/k8s/base/{manifest}"][1]["spec"]["template"]["spec"]
        assert spec["automountServiceAccountToken"] is False
        assert "limits" in spec["containers"][0]["resources"]
        assert "requests" in spec["containers"][0]["resources"]

    # NetworkPolicies cover CoreDNS, exclude CGNAT/loopback/metadata, and scope DB/Temporal + egress.
    netpol_docs = {doc["metadata"]["name"]: doc for doc in parsed["deploy/k8s/base/networkpolicy.yaml"]}
    egress_except = netpol_docs["worker-sandbox-egress"]["spec"]["egress"][1]["to"][0]["ipBlock"]["except"]
    for cidr in ("10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16"):
        assert cidr in egress_except
    dns_peers = netpol_docs["worker-sandbox-egress"]["spec"]["egress"][0]["to"]
    assert any(peer["podSelector"]["matchLabels"].get("app.kubernetes.io/name") == "coredns" for peer in dns_peers)
    db_rule = netpol_docs["control-data-ingress"]["spec"]["ingress"][0]
    assert {p["port"] for p in db_rule["ports"]} == {5432, 7233}
    allowed_components = {peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"] for peer in db_rule["from"]}
    assert allowed_components == {"intake", "orchestrator"}
    assert {"intake-ingress", "intake-egress", "index-service-ingress", "index-service-egress"} <= set(netpol_docs)
    intake_egress_ports = {p["port"] for rule in netpol_docs["intake-egress"]["spec"]["egress"] for p in rule["ports"]}
    assert intake_egress_ports == {53, 5432, 7233, 8081}
    idx_egress = netpol_docs["index-service-egress"]["spec"]["egress"]
    assert {p["port"] for rule in idx_egress for p in rule["ports"]} == {53, 443}
    idx_except = idx_egress[1]["to"][0]["ipBlock"]["except"]
    for cidr in ("10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16"):
        assert cidr in idx_except

    # gVisor overlay enables RuntimeClass runsc on worker sandboxes.
    assert parsed["deploy/k8s/overlays/gvisor/runtimeclass-gvisor.yaml"][0]["handler"] == "runsc"
    assert (
        parsed["deploy/k8s/overlays/gvisor/patch-worker-runtimeclass.yaml"][0]["template"]["spec"]["runtimeClassName"]
        == "gvisor"
    )

    # Docker Compose keeps least privilege on intake, enforces DATABASE_URL, and runs Alembic via migrate service.
    compose = parsed["deploy/compose/docker-compose.yml"][0]
    migrate_svc = compose["services"]["migrate"]
    assert migrate_svc["command"] == ["eidos-factory", "db-upgrade"]
    assert migrate_svc["restart"] == "no"
    assert ":?" in migrate_svc["environment"]["DATABASE_URL"]
    assert compose["services"]["intake"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert "GITHUB_TOKEN" not in compose["services"]["intake"]["environment"]
    assert "GITLAB_TOKEN" not in compose["services"]["intake"]["environment"]
    assert ":?" in compose["services"]["intake"]["environment"]["DATABASE_URL"]
    for svc_name in ("migrate", "intake", "index-service"):
        svc = compose["services"][svc_name]
        assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"]
