"""Static structural and security checks on Dockerfiles, Compose, Kustomize manifests, environment.json, and .devcontainer."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, cast

import fast_yaml
import orjson
import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.invariant
def test_compose_and_kustomize_manifests_valid_and_isolated() -> None:
    """Verify INV-DEPLOY-ISOLATION across Dockerfiles, Compose, K8s manifests/RBAC/NetworkPolicies, and environment.json."""
    # All Python Dockerfiles pin uv==0.13.13, use Python 3.14, numeric UID 1000:1000, and install eidos-ai==1.4.0
    # (with [semantic] extra strictly on apps/index-service/Dockerfile) as non-root.
    worker_df = (REPO_ROOT / "apps/worker/Dockerfile.sandbox").read_text(encoding="utf-8")
    service_dockerfiles = {
        "apps/worker/Dockerfile": "eidos-factory-worker",
        "apps/intake/Dockerfile": "eidos-factory-intake",
        "apps/index-service/Dockerfile": "eidos-factory-index-service",
        "apps/console-api/Dockerfile": "eidos-factory-console-api",
    }
    all_python_dfs = {"apps/worker/Dockerfile.sandbox": worker_df}
    for df_name in service_dockerfiles:
        all_python_dfs[df_name] = (REPO_ROOT / df_name).read_text(encoding="utf-8")

    for df_name, df_text in all_python_dfs.items():
        assert "FROM python:3.14-slim-bookworm" in df_text, df_name
        assert "ARG UV_VERSION=0.13.13" in df_text, df_name
        assert "USER 1000:1000" in df_text, df_name
        expected_install = (
            'uv tool install "eidos-ai[semantic]==1.4.0"'
            if df_name == "apps/index-service/Dockerfile"
            else "uv tool install eidos-ai==1.4.0"
        )
        assert expected_install in df_text, df_name
        assert df_text.index("USER 1000:1000") < df_text.index(expected_install), df_name
        assert 'UV_TOOL_BIN_DIR="/opt/eidos/bin"' in df_text, df_name

    # Worker sandbox Dockerfile installs tools under /opt/eidos (never shadowed by /home/worker emptyDir), starts RUN with set -eu,
    # verifies Goose release tarball with sha256sum (zero pipe-to-shell), and chowns /workspace + /opt/eidos before USER.
    assert "RUN set -eu;" in worker_df
    assert "sha256sum -c -" in worker_df
    assert re.search(r"\|\s*(?:bash|sh)\b", worker_df) is None
    assert "ARG TARGETARCH" in worker_df
    assert "COPY --chown=1000:1000 .agents/skills /opt/eidos/skills" in worker_df
    assert (
        "COPY --chown=1000:1000 --chmod=0555 packages/factory-core/src/factory_core/adapters/acp.py /opt/eidos/bin/eidos_acp_runner.py"
        in worker_df
    )
    assert "/opt/eidos/bin/goose" in worker_df
    assert "/opt/eidos/bin/opencode" in worker_df
    assert "ARG OPENCODE_VERSION=v2.6.7" in worker_df
    assert "ARG ORJSON_VERSION=3.13.0" in worker_df
    assert worker_df.index("chown -R 1000:1000 /workspace /home/worker /opt/eidos") < worker_df.index("USER 1000:1000")

    # All four Python service Dockerfiles install only their workspace package with --no-editable --no-cache under /opt/eidos.
    for df_name, expected_pkg in service_dockerfiles.items():
        df_text = all_python_dfs[df_name]
        assert f"uv sync --frozen --no-dev --no-editable --no-cache --package {expected_pkg}" in df_text, df_name
        assert df_text.index("chown -R 1000:1000 /app /home/factory /opt/eidos") < df_text.index("USER 1000:1000"), (
            df_name
        )
    assert "alembic.ini" not in all_python_dfs["apps/intake/Dockerfile"]
    assert "alembic.ini" not in all_python_dfs["apps/worker/Dockerfile"]

    # Default protectedPaths seeded in PostgreSQL must protect all six Dockerfiles and .dockerignore.
    from factory_core.config import DEFAULT_PROTECTED_PATHS
    from factory_core.gatekeeper import find_protected_path_violations

    guarded_docker_files = [
        *all_python_dfs,
        "apps/console/Dockerfile",
        ".dockerignore",
    ]
    assert set(find_protected_path_violations(guarded_docker_files, DEFAULT_PROTECTED_PATHS)) == set(
        guarded_docker_files
    )

    deploy_dir = REPO_ROOT / "deploy"
    yaml_files = sorted(deploy_dir.rglob("*.yaml")) + sorted(deploy_dir.rglob("*.yml"))
    assert yaml_files

    parsed: dict[str, list[dict[Any, Any]]] = {}
    for path in yaml_files:
        raw_docs = [doc for doc in fast_yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc is not None]
        assert raw_docs, f"Empty YAML manifest: {path}"
        docs: list[dict[Any, Any]] = []
        for doc in raw_docs:
            assert isinstance(doc, dict), f"Non-mapping YAML document in {path}"
            docs.append(doc)
        parsed[str(path.relative_to(REPO_ROOT))] = docs

    # Kustomize base registers migrate-job.yaml and worker.yaml.
    kustom_resources = set(parsed["deploy/k8s/base/kustomization.yaml"][0]["resources"])
    assert {"migrate-job.yaml", "worker.yaml"} <= kustom_resources

    # Postgres StatefulSet enforces non-root UID 70 + PG 18 image/PGDATA/mountPath; Temporal enforces UID 1000 + RuntimeDefault.
    pg_spec = parsed["deploy/k8s/base/postgres.yaml"][1]["spec"]["template"]["spec"]
    assert pg_spec["securityContext"]["runAsNonRoot"] is True
    assert pg_spec["securityContext"]["runAsUser"] == 70
    assert pg_spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    pg_container = pg_spec["containers"][0]
    assert pg_container["image"] == "postgres:18-alpine"
    pg_env = {e["name"]: e.get("value") for e in pg_container["env"]}
    assert pg_env["PGDATA"] == "/var/lib/postgresql/18/docker"
    assert pg_container["volumeMounts"][0]["mountPath"] == "/var/lib/postgresql"

    temporal_spec = parsed["deploy/k8s/base/temporal.yaml"][1]["spec"]["template"]["spec"]
    assert temporal_spec["securityContext"]["runAsNonRoot"] is True
    assert temporal_spec["securityContext"]["runAsUser"] == 1000
    assert temporal_spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}

    # Worker PodTemplate uses worker:0.1, numeric UID 1000, single-provider secretKeyRef (NO envFrom), writable /home/worker.
    sandbox_spec = parsed["deploy/k8s/base/worker-sandbox-template.yaml"][0]["template"]["spec"]
    assert sandbox_spec["automountServiceAccountToken"] is False
    assert sandbox_spec["securityContext"]["runAsNonRoot"] is True
    assert sandbox_spec["securityContext"]["runAsUser"] == 1000
    assert sandbox_spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    sandbox_container = sandbox_spec["containers"][0]
    assert sandbox_container["image"] == "ghcr.io/mchawa/eidos-factory/worker:0.1"
    assert "envFrom" not in sandbox_container
    secret_refs = [
        e["valueFrom"]["secretKeyRef"]["name"]
        for e in sandbox_container["env"]
        if isinstance(e.get("valueFrom"), dict) and "secretKeyRef" in e["valueFrom"]
    ]
    assert secret_refs == ["eidos-factory-worker-secrets", "eidos-factory-index-read-secrets"]
    assert all("control" not in name.lower() for name in secret_refs)
    assert sandbox_container["securityContext"]["readOnlyRootFilesystem"] is True
    assert sandbox_container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert {"/workspace", "/tmp", "/home/worker"} <= {m["mountPath"] for m in sandbox_container["volumeMounts"]}

    # Control-plane worker Deployment + least-privilege Role: ZERO secrets read access and ZERO LLM API keys mounted.
    worker_docs = {doc["kind"]: doc for doc in parsed["deploy/k8s/base/worker.yaml"]}
    assert {"ServiceAccount", "Role", "RoleBinding", "Deployment"} <= set(worker_docs)
    role_resources = {res for rule in worker_docs["Role"]["rules"] for res in rule["resources"]}
    assert "secrets" not in role_resources
    assert {"jobs", "pods", "pods/log", "configmaps"} == role_resources
    cp_worker_spec = worker_docs["Deployment"]["spec"]["template"]["spec"]
    assert cp_worker_spec["serviceAccountName"] == "eidos-factory-worker"
    assert cp_worker_spec["securityContext"]["runAsNonRoot"] is True
    assert cp_worker_spec["securityContext"]["runAsUser"] == 1000
    cp_worker_container = cp_worker_spec["containers"][0]
    assert cp_worker_container["securityContext"]["readOnlyRootFilesystem"] is True
    assert "envFrom" not in cp_worker_container
    cp_worker_args = cp_worker_container["args"]
    assert "serve-worker" in cp_worker_args and "k8s" in cp_worker_args and "postgres" in cp_worker_args
    assert "--index-service-url" in cp_worker_args and "http://index-service:8081" in cp_worker_args
    cp_worker_env = {e["name"]: e for e in cp_worker_container["env"]}
    assert cp_worker_env["FACTORY_API_TOKEN"]["valueFrom"]["secretKeyRef"] == {
        "name": "eidos-factory-control-secrets",
        "key": "FACTORY_API_TOKEN",
    }
    for llm_key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        assert llm_key not in cp_worker_env

    # Migration Job runs db-upgrade (idempotent seeding) with readOnlyRootFilesystem and automountServiceAccountToken=false.
    migrate_job_spec = parsed["deploy/k8s/base/migrate-job.yaml"][0]["spec"]["template"]["spec"]
    assert migrate_job_spec["automountServiceAccountToken"] is False
    assert migrate_job_spec["securityContext"]["runAsNonRoot"] is True
    migrate_cmd = " ".join(migrate_job_spec["containers"][0]["command"])
    assert "eidos-factory db-upgrade" in migrate_cmd
    assert "register-repo" not in migrate_cmd
    assert migrate_job_spec["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True

    # intake uses least-privilege secretKeyRef env vars (no Forge write tokens) and numeric UID.
    intake_spec = parsed["deploy/k8s/base/intake.yaml"][1]["spec"]["template"]["spec"]
    assert intake_spec["securityContext"]["runAsUser"] == 1000
    assert intake_spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    intake_env_names = {entry["name"] for entry in intake_spec["containers"][0]["env"]}
    assert "GITHUB_TOKEN" not in intake_env_names and "GITLAB_TOKEN" not in intake_env_names
    assert {"DATABASE_URL", "FACTORY_API_TOKEN", "GITHUB_WEBHOOK_SECRET", "GITLAB_WEBHOOK_TOKEN"} <= intake_env_names
    assert "envFrom" not in intake_spec["containers"][0]

    # index-service runs DB-free with single RWO PVC mounted at /snapshots and /models, numeric UID, and split tokens.
    idx_spec = parsed["deploy/k8s/base/index-service.yaml"][1]["spec"]["template"]["spec"]
    assert idx_spec["securityContext"]["runAsUser"] == 1000
    assert "envFrom" not in idx_spec["containers"][0]
    idx_env_names = {entry["name"] for entry in idx_spec["containers"][0]["env"]}
    assert "DATABASE_URL" not in idx_env_names
    assert {"FACTORY_API_TOKEN", "INDEX_READ_TOKEN"} <= idx_env_names
    idx_mounts = {m["mountPath"]: m for m in idx_spec["containers"][0]["volumeMounts"]}
    assert idx_mounts["/snapshots"]["name"] == "index-service-data"
    assert idx_mounts["/snapshots"]["subPath"] == "snapshots"
    assert idx_mounts["/snapshots"].get("readOnly") is not True
    assert idx_mounts["/models"]["name"] == "index-service-data"
    assert idx_mounts["/models"]["subPath"] == "models"
    assert idx_mounts["/models"].get("readOnly") is not True

    # apps/console/Dockerfile runs React Router SSR as non-root UID 1000:1000 without npx writes or broad apps/console/ copy.
    console_df = (REPO_ROOT / "apps/console/Dockerfile").read_text(encoding="utf-8")
    assert "FROM node:22-slim" in console_df
    assert "USER 1000:1000" in console_df
    assert "react-router-serve" in console_df
    assert "COPY apps/console/ ./" not in console_df
    assert "COPY apps/console/app ./app" in console_df

    # Root .dockerignore excludes host node_modules, virtualenvs, and local .env secrets.
    root_dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    for pattern in ("apps/console/node_modules", ".venv", "deploy/compose/.env"):
        assert pattern in root_dockerignore

    # console-api runs multi-replica RollingUpdate backed by PostgreSQL circuit breaker and LISTEN/NOTIFY SSE.
    console_api_deploy = parsed["deploy/k8s/base/console-api.yaml"][1]["spec"]
    assert console_api_deploy["replicas"] >= 2
    assert console_api_deploy["strategy"]["type"] == "RollingUpdate"

    # Non-API-calling K8s workloads disable SA token automount and declare CPU/memory limits.
    for manifest in (
        "intake.yaml",
        "console-api.yaml",
        "console.yaml",
        "index-service.yaml",
        "postgres.yaml",
        "temporal.yaml",
    ):
        spec = parsed[f"deploy/k8s/base/{manifest}"][1]["spec"]["template"]["spec"]
        assert spec["automountServiceAccountToken"] is False
        assert "limits" in spec["containers"][0]["resources"]
        assert "requests" in spec["containers"][0]["resources"]

    # console web BFF never mounts DATABASE_URL or Forge tokens.
    console_spec = parsed["deploy/k8s/base/console.yaml"][1]["spec"]["template"]["spec"]
    assert console_spec["securityContext"]["runAsUser"] == 1000
    assert "envFrom" not in console_spec["containers"][0]
    console_env_names = {entry["name"] for entry in console_spec["containers"][0]["env"]}
    assert {"CONSOLE_API_URL", "FACTORY_API_TOKEN", "CONSOLE_SESSION_SECRET"} <= console_env_names
    assert "DATABASE_URL" not in console_env_names and "GITHUB_TOKEN" not in console_env_names

    # NetworkPolicies cover CoreDNS (ports 53 & 5353), exclude metadata CIDRs, and scope DB/Temporal + worker/migration/console.
    netpol_docs = {doc["metadata"]["name"]: doc for doc in parsed["deploy/k8s/base/networkpolicy.yaml"]}
    assert {
        "worker-sandbox-egress",
        "control-data-ingress",
        "intake-ingress",
        "intake-egress",
        "index-service-ingress",
        "index-service-egress",
        "worker-egress",
        "migration-egress",
        "console-api-ingress",
        "console-api-egress",
        "console-ingress",
        "console-egress",
    } <= set(netpol_docs)
    for egress_policy in (
        "worker-sandbox-egress",
        "intake-egress",
        "index-service-egress",
        "worker-egress",
        "migration-egress",
        "console-api-egress",
        "console-egress",
    ):
        dns_ports = {p["port"] for p in netpol_docs[egress_policy]["spec"]["egress"][0]["ports"]}
        assert {53, 5353} <= dns_ports

    egress_except = netpol_docs["worker-sandbox-egress"]["spec"]["egress"][1]["to"][0]["ipBlock"]["except"]
    for cidr in ("10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16"):
        assert cidr in egress_except
    dns_peers = netpol_docs["worker-sandbox-egress"]["spec"]["egress"][0]["to"]
    assert any(peer["podSelector"]["matchLabels"].get("app.kubernetes.io/name") == "coredns" for peer in dns_peers)
    intake_egress_ports = {p["port"] for rule in netpol_docs["intake-egress"]["spec"]["egress"] for p in rule["ports"]}
    assert intake_egress_ports == {53, 5353, 5432, 7233, 8081}
    console_egress_ports = {
        p["port"] for rule in netpol_docs["console-egress"]["spec"]["egress"] for p in rule["ports"]
    }
    assert console_egress_ports == {53, 5353, 8082}
    idx_egress = netpol_docs["index-service-egress"]["spec"]["egress"]
    assert {p["port"] for rule in idx_egress for p in rule["ports"]} == {53, 5353, 443}
    idx_except = idx_egress[1]["to"][0]["ipBlock"]["except"]
    for cidr in ("10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16"):
        assert cidr in idx_except
    worker_egress_ip_except = netpol_docs["worker-egress"]["spec"]["egress"][-1]["to"][0]["ipBlock"]["except"]
    assert "169.254.0.0/16" in worker_egress_ip_except
    db_rule = netpol_docs["control-data-ingress"]["spec"]["ingress"][0]
    assert {p["port"] for p in db_rule["ports"]} == {5432, 7233}
    allowed_components = {peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"] for peer in db_rule["from"]}
    assert allowed_components == {"intake", "console-api", "orchestrator", "worker", "migration"}
    idx_allowed = {
        peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
        for peer in netpol_docs["index-service-ingress"]["spec"]["ingress"][0]["from"]
    }
    assert idx_allowed == {"intake", "console-api", "orchestrator", "worker", "worker-sandbox"}

    # gVisor overlay enables RuntimeClass runsc on worker sandboxes.
    assert parsed["deploy/k8s/overlays/gvisor/runtimeclass-gvisor.yaml"][0]["handler"] == "runsc"
    assert (
        parsed["deploy/k8s/overlays/gvisor/patch-worker-runtimeclass.yaml"][0]["template"]["spec"]["runtimeClassName"]
        == "gvisor"
    )

    # K8s control-plane workloads use dedicated per-app images (worker-control stays distinct from sandbox worker:0.1).
    assert parsed["deploy/k8s/base/migrate-job.yaml"][0]["spec"]["template"]["spec"]["containers"][0]["image"].endswith(
        "/intake:0.1"
    )
    assert parsed["deploy/k8s/base/intake.yaml"][1]["spec"]["template"]["spec"]["containers"][0]["image"].endswith(
        "/intake:0.1"
    )
    assert cp_worker_container["image"].endswith("/worker-control:0.1")
    assert parsed["deploy/k8s/base/index-service.yaml"][1]["spec"]["template"]["spec"]["containers"][0][
        "image"
    ].endswith("/index-service:0.1")
    assert parsed["deploy/k8s/base/console-api.yaml"][1]["spec"]["template"]["spec"]["containers"][0]["image"].endswith(
        "/console-api:0.1"
    )

    # Docker Compose: Temporal healthcheck, migrate runs db-upgrade, per-app Dockerfiles, hardened worker & console.
    compose = parsed["deploy/compose/docker-compose.yml"][0]
    expected_compose_dockerfiles = {
        "migrate": "apps/intake/Dockerfile",
        "intake": "apps/intake/Dockerfile",
        "worker": "apps/worker/Dockerfile",
        "index-service": "apps/index-service/Dockerfile",
        "console-api": "apps/console-api/Dockerfile",
        "console": "apps/console/Dockerfile",
    }
    for svc_name, expected_df in expected_compose_dockerfiles.items():
        assert compose["services"][svc_name]["build"]["dockerfile"] == expected_df
    assert compose["services"]["postgres"]["image"] == "postgres:18-alpine"
    assert "postgres_data:/var/lib/postgresql" in compose["services"]["postgres"]["volumes"]
    assert "healthcheck" in compose["services"]["temporal"]
    assert compose["services"]["temporal-ui"]["depends_on"]["temporal"]["condition"] == "service_healthy"
    assert "127.0.0.1:8233:8080" in compose["services"]["temporal-ui"]["ports"]
    migrate_svc = compose["services"]["migrate"]
    migrate_compose_cmd = " ".join(migrate_svc["command"])
    assert "eidos-factory db-upgrade" in migrate_compose_cmd
    assert "register-repo" not in migrate_compose_cmd
    assert migrate_svc["restart"] == "no"
    assert ":?" in migrate_svc["environment"]["DATABASE_URL"]
    assert compose["services"]["intake"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert compose["services"]["intake"]["depends_on"]["temporal"]["condition"] == "service_healthy"
    assert compose["services"]["console-api"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert compose["services"]["console-api"]["depends_on"]["temporal"]["condition"] == "service_healthy"
    assert "GITHUB_TOKEN" not in compose["services"]["intake"]["environment"]
    assert "GITLAB_TOKEN" not in compose["services"]["intake"]["environment"]
    assert "DATABASE_URL" not in compose["services"]["console"]["environment"]
    assert ":?" in compose["services"]["intake"]["environment"]["DATABASE_URL"]
    compose_worker = compose["services"]["worker"]
    assert compose_worker["profiles"] == ["worker"]
    assert "--runner" in compose_worker["command"] and "k8s" in compose_worker["command"]
    assert (
        "--index-service-url" in compose_worker["command"] and "http://index-service:8081" in compose_worker["command"]
    )
    assert ":?" in compose_worker["environment"]["FACTORY_API_TOKEN"]
    for llm_key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        assert llm_key not in compose_worker["environment"]
    for svc_name in ("migrate", "intake", "worker", "index-service", "console-api", "console"):
        svc = compose["services"][svc_name]
        assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"]

    # .agents/environment.json is POSIX /bin/sh-safe (no pipefail), pins uv 0.13.13 and eidos-ai==1.4.0.
    env_json = orjson.loads((REPO_ROOT / ".agents/environment.json").read_bytes())
    install_cmd = env_json["install"]
    assert "set -eu;" in install_cmd
    assert "pipefail" not in install_cmd
    assert "uv/0.13.13/install.sh" in install_cmd
    assert "eidos-ai==1.4.0" in install_cmd
    sh_check = subprocess.run(["/bin/sh", "-n", "-c", install_cmd], capture_output=True, text=True, check=False)
    assert sh_check.returncode == 0, sh_check.stderr


def _strip_jsonc_line_comments(text: str) -> str:
    """Strip // line comments outside double-quoted JSON strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def test_devcontainer_config_and_post_create_valid() -> None:
    """Validate .devcontainer JSONC, 1:1 SHA-256 feature lock parity, executable post-create.sh, and protectedPaths."""
    dc_dir = REPO_ROOT / ".devcontainer"
    dc_json_raw = (dc_dir / "devcontainer.json").read_text(encoding="utf-8")
    dc_cfg = orjson.loads(_strip_jsonc_line_comments(dc_json_raw))
    lock_cfg = orjson.loads((dc_dir / "devcontainer-lock.json").read_bytes())

    assert dc_cfg["image"] == "ubuntu:26.04"
    assert dc_cfg["remoteUser"] == "ubuntu"
    assert dc_cfg["updateRemoteUserUID"] is True
    assert dc_cfg["containerEnv"]["UV_LINK_MODE"] == "copy"
    assert dc_cfg["postCreateCommand"] == "bash .devcontainer/post-create.sh"
    assert set(dc_cfg["forwardPorts"]) == {3000, 5173, 8000, 8080, 8081, 8082, 8233, 7233, 5432}
    assert set(dc_cfg["portsAttributes"]) == {str(p) for p in dc_cfg["forwardPorts"]}
    assert any("source=eidos-factory-gemini-config," in m for m in dc_cfg["mounts"])
    assert dc_cfg["features"]["ghcr.io/devcontainers/features/node:latest"] == {
        "version": "22",
        "pnpmVersion": "12.21.0",
    }

    # Exact 1:1 SHA-256 lockfile parity for every declared feature.
    declared_features = set(dc_cfg["features"])
    locked_features = set(lock_cfg["features"])
    assert declared_features and declared_features == locked_features
    for feature, meta in lock_cfg["features"].items():
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", meta["integrity"]), f"Invalid sha256 integrity on {feature}"
        assert f"@{meta['integrity']}" in meta["resolved"], f"Resolved digest mismatch on {feature}"

    post_create = dc_dir / "post-create.sh"
    assert post_create.is_file()
    assert (post_create.stat().st_mode & 0o111) != 0, ".devcontainer/post-create.sh must be executable"
    post_text = post_create.read_text(encoding="utf-8")
    assert post_text.startswith("#!/usr/bin/env bash\nset -euo pipefail\n")
    assert "uv python install --default 3.14" in post_text
    assert "uv sync --locked --all-groups" in post_text
    assert "eidos-ai==1.4.0" in post_text
    assert "(cd apps/console && pnpm install --frozen-lockfile)" in post_text
    assert 'COMPANION_EIDOS_DIR=".companion_repos/eidos"' in post_text
    assert 'COMPANION_EIDOS_URL="https://github.com/mchawa/eidos.git"' in post_text
    assert ".companion_repos/" in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".companion_repos" in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    bash_check = subprocess.run(["bash", "-n", str(post_create)], capture_output=True, text=True, check=False)
    assert bash_check.returncode == 0, bash_check.stderr

    # Autonomous workers must not be able to tamper with .devcontainer bootstrap scripts.
    from factory_core.config import DEFAULT_PROTECTED_PATHS

    assert ".devcontainer/**" in DEFAULT_PROTECTED_PATHS


def test_ci_compose_smoke_and_ghcr_release_workflows_valid() -> None:
    """Validate CI compose-smoke and multi-arch GHCR release workflows for SHA pinning, hardening, and 6-image K8s parity."""
    raw_ci = fast_yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    raw_release = fast_yaml.safe_load((REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    assert isinstance(raw_ci, dict) and isinstance(raw_release, dict)
    ci_wf: dict[str, Any] = cast(dict[str, Any], raw_ci)
    release_wf: dict[str, Any] = cast(dict[str, Any], raw_release)

    # Top-level permissions stay least-privilege (contents: read) on both workflows.
    assert ci_wf["permissions"] == {"contents": "read"}
    assert release_wf["permissions"] == {"contents": "read"}
    assert release_wf["concurrency"]["cancel-in-progress"] is False

    # Every action across both workflows must be pinned to a 40-char commit SHA, every checkout disables
    # persist-credentials, and no run: script may interpolate raw ${{ ... }} expressions (zizmor template injection).
    for wf_name, wf in (("ci.yml", ci_wf), ("release.yml", release_wf)):
        for job_name, job in wf["jobs"].items():
            assert isinstance(job.get("timeout-minutes"), int) and job["timeout-minutes"] > 0, (wf_name, job_name)
            for step in job["steps"]:
                uses = step.get("uses")
                if uses is not None:
                    assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", uses), f"Unpinned action in {wf_name}:{job_name}: {uses}"
                    if uses.startswith("actions/checkout@"):
                        assert step.get("with", {}).get("persist-credentials") is False, (wf_name, job_name)
                run_script = step.get("run")
                if run_script is not None:
                    assert "${{" not in run_script, f"Raw template interpolation in {wf_name}:{job_name}"

    # compose-smoke builds worker-control + worker-sandbox explicitly, runs Compose up --build (covering the other 4),
    # passes bash -n syntax validation, dumps logs on failure, and always tears down the stack.
    smoke_job = ci_wf["jobs"]["compose-smoke"]
    smoke_steps = smoke_job["steps"]
    smoke_scripts = [step["run"] for step in smoke_steps if "run" in step]
    combined_smoke = "\n".join(smoke_scripts)
    assert re.search(r"apps/worker/Dockerfile(?!\.sandbox)\b", combined_smoke) is not None
    assert "eidos-factory/worker-control:smoke" in combined_smoke
    assert "apps/worker/Dockerfile.sandbox" in combined_smoke
    assert "eidos-factory/worker-sandbox:smoke" in combined_smoke
    assert "deploy/compose/docker-compose.yml up -d --build" in combined_smoke
    failure_steps = [step for step in smoke_steps if step.get("if") == "failure()"]
    always_steps = [step for step in smoke_steps if step.get("if") == "always()"]
    assert any("logs --no-color" in step.get("run", "") for step in failure_steps)
    assert any(
        "deploy/compose/docker-compose.yml down -v --remove-orphans" in step.get("run", "") for step in always_steps
    )

    for script in smoke_scripts:
        bash_check = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True, check=False)
        assert bash_check.returncode == 0, bash_check.stderr

    # release.yml triggers on semver tags + workflow_dispatch dry-run default (push_images=false).
    release_on = release_wf.get("on", release_wf.get(True))
    assert isinstance(release_on, dict)
    assert "tags" in release_on["push"]
    dispatch_input = release_on["workflow_dispatch"]["inputs"]["push_images"]
    assert dispatch_input["type"] == "boolean"
    assert dispatch_input["default"] is False

    pub_job = release_wf["jobs"]["publish-images"]
    assert pub_job["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
    }
    matrix_entries = pub_job["strategy"]["matrix"]["include"]
    matrix_map = {entry["name"]: entry["dockerfile"] for entry in matrix_entries}
    expected_images = {
        "intake": "apps/intake/Dockerfile",
        "index-service": "apps/index-service/Dockerfile",
        "console-api": "apps/console-api/Dockerfile",
        "worker-control": "apps/worker/Dockerfile",
        "worker": "apps/worker/Dockerfile.sandbox",
        "console": "apps/console/Dockerfile",
    }
    assert matrix_map == expected_images
    for df_rel in matrix_map.values():
        assert (REPO_ROOT / df_rel).is_file(), f"Missing Dockerfile: {df_rel}"

    # Every ghcr.io/mchawa/eidos-factory/<name> image referenced by K8s base manifests must be built by release.yml.
    k8s_ghcr_names: set[str] = set()
    for path in sorted((REPO_ROOT / "deploy/k8s/base").glob("*.yaml")):
        for match in re.finditer(r"ghcr\.io/mchawa/eidos-factory/([a-z0-9-]+):", path.read_text(encoding="utf-8")):
            k8s_ghcr_names.add(match.group(1))
    assert k8s_ghcr_names == set(expected_images)

    # Disable GHA cache restoration in setup actions inside privileged release jobs.
    qemu_step = next(s for s in pub_job["steps"] if s.get("uses", "").startswith("docker/setup-qemu-action@"))
    assert qemu_step["with"]["cache-image"] is False
    buildx_step = next(s for s in pub_job["steps"] if s.get("uses", "").startswith("docker/setup-buildx-action@"))
    assert buildx_step["with"]["cache-binary"] is False

    # Build step compiles linux/amd64,linux/arm64 with SBOM and no GHA cache poisoning; login/push/attest gate on dry-run.
    login_step = next(s for s in pub_job["steps"] if s.get("uses", "").startswith("docker/login-action@"))
    assert "github.event_name == 'push'" in login_step["if"]
    assert "inputs.push_images" in login_step["if"]

    build_step = next(s for s in pub_job["steps"] if s.get("id") == "build")
    assert build_step["with"]["platforms"] == "linux/amd64,linux/arm64"
    assert build_step["with"]["sbom"] is True
    assert build_step["with"]["provenance"] is False
    assert isinstance(build_step["with"]["push"], str)
    assert "github.event_name == 'push'" in build_step["with"]["push"]
    assert "inputs.push_images" in build_step["with"]["push"]
    assert "cache-from" not in build_step["with"]
    assert "cache-to" not in build_step["with"]

    attest_step = next(s for s in pub_job["steps"] if s.get("uses", "").startswith("actions/attest-build-provenance@"))
    assert "github.event_name == 'push'" in attest_step["if"]
    assert "inputs.push_images" in attest_step["if"]
    assert attest_step["with"]["push-to-registry"] is True
    for step in pub_job["steps"]:
        if "run" in step:
            bash_check = subprocess.run(["bash", "-n"], input=step["run"], capture_output=True, text=True, check=False)
            assert bash_check.returncode == 0, bash_check.stderr


def _load_yaml_docs(rel_path: str) -> list[dict[str, Any]]:
    raw = [
        doc for doc in fast_yaml.safe_load_all((REPO_ROOT / rel_path).read_text(encoding="utf-8")) if doc is not None
    ]
    assert raw, f"Empty YAML file: {rel_path}"
    docs: list[dict[str, Any]] = []
    for doc in raw:
        assert isinstance(doc, dict), f"Non-mapping YAML document in {rel_path}"
        docs.append(cast(dict[str, Any], doc))
    return docs


@pytest.mark.invariant
def test_index_service_and_sandbox_snapshot_isolation() -> None:
    """Verify INV-INDEX-SANDBOX-EGRESS-SCOPED across K8s manifests, standalone index-only stacks, and sandbox runners."""
    # 1. Kubernetes NetworkPolicy: worker-sandbox egress allows index-service TCP 8081 only (blocks 5432/7233/8080/8082),
    # index-service-ingress accepts worker-sandbox/intake/console-api/worker on 8081, and index-service-egress blocks 5432.
    netpol_docs = {doc["metadata"]["name"]: doc for doc in _load_yaml_docs("deploy/k8s/base/networkpolicy.yaml")}
    sandbox_egress_rules = netpol_docs["worker-sandbox-egress"]["spec"]["egress"]
    sandbox_ports = {p["port"] for rule in sandbox_egress_rules for p in rule["ports"]}
    assert sandbox_ports == {53, 5353, 443, 8081}
    for blocked_port in (5432, 7233, 8080, 8082):
        assert blocked_port not in sandbox_ports
    idx_egress_rule = next(
        rule for rule in sandbox_egress_rules if any(p["port"] == 8081 for p in rule.get("ports", []))
    )
    assert idx_egress_rule["ports"] == [{"protocol": "TCP", "port": 8081}]
    assert idx_egress_rule["to"] == [{"podSelector": {"matchLabels": {"app.kubernetes.io/component": "index-service"}}}]

    idx_ingress_rule = netpol_docs["index-service-ingress"]["spec"]["ingress"][0]
    assert idx_ingress_rule["ports"] == [{"protocol": "TCP", "port": 8081}]
    idx_ingress_from = {
        peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"] for peer in idx_ingress_rule["from"]
    }
    assert {"worker-sandbox", "intake", "console-api", "worker"} <= idx_ingress_from

    idx_out_ports = {p["port"] for rule in netpol_docs["index-service-egress"]["spec"]["egress"] for p in rule["ports"]}
    assert 5432 not in idx_out_ports
    assert idx_out_ports == {53, 5353, 443}

    # 2. K8s index-service.yaml: doc[0]=Service, doc[1]=Deployment (replicas=1, Recreate, 2Gi memory limit, single RWO PVC
    # index-service-data with subPath snapshots & models, sizeLimit on emptyDir, split INDEX_READ_TOKEN, zero DATABASE_URL),
    # doc[2]=PersistentVolumeClaim.
    idx_docs = _load_yaml_docs("deploy/k8s/base/index-service.yaml")
    assert len(idx_docs) == 3
    assert idx_docs[0]["kind"] == "Service" and idx_docs[0]["spec"]["ports"][0]["port"] == 8081
    idx_deploy = idx_docs[1]
    assert idx_deploy["kind"] == "Deployment"
    assert idx_deploy["spec"]["replicas"] == 1
    assert idx_deploy["spec"]["strategy"] == {"type": "Recreate"}
    idx_pod_spec = idx_deploy["spec"]["template"]["spec"]
    idx_container = idx_pod_spec["containers"][0]
    assert idx_container["resources"]["limits"]["memory"] == "2Gi"
    idx_args = idx_container["args"]
    for expected_flag in (
        "--snapshot-dir",
        "/snapshots",
        "--model-dir",
        "/models",
        "--api-token-env",
        "FACTORY_API_TOKEN",
        "--read-token-env",
        "INDEX_READ_TOKEN",
    ):
        assert expected_flag in idx_args
    idx_env = {e["name"]: e for e in idx_container["env"]}
    assert "DATABASE_URL" not in idx_env
    assert idx_env["FACTORY_API_TOKEN"]["valueFrom"]["secretKeyRef"] == {
        "name": "eidos-factory-control-secrets",
        "key": "FACTORY_API_TOKEN",
    }
    assert idx_env["INDEX_READ_TOKEN"]["valueFrom"]["secretKeyRef"] == {
        "name": "eidos-factory-index-read-secrets",
        "key": "INDEX_READ_TOKEN",
    }
    assert "control" not in idx_env["INDEX_READ_TOKEN"]["valueFrom"]["secretKeyRef"]["name"].lower()
    idx_mounts = {m["mountPath"]: m for m in idx_container["volumeMounts"]}
    assert idx_mounts["/snapshots"] == {"name": "index-service-data", "mountPath": "/snapshots", "subPath": "snapshots"}
    assert idx_mounts["/models"] == {"name": "index-service-data", "mountPath": "/models", "subPath": "models"}
    idx_volumes = {v["name"]: v for v in idx_pod_spec["volumes"]}
    assert idx_volumes["index-service-data"] == {
        "name": "index-service-data",
        "persistentVolumeClaim": {"claimName": "index-service-data"},
    }
    for vol_name, vol in idx_volumes.items():
        if "emptyDir" in vol:
            assert "sizeLimit" in vol["emptyDir"], f"Missing sizeLimit on emptyDir volume '{vol_name}'"

    idx_pvc = idx_docs[2]
    assert idx_pvc["kind"] == "PersistentVolumeClaim"
    assert idx_pvc["metadata"]["name"] == "index-service-data"
    assert idx_pvc["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert idx_pvc["spec"]["resources"]["requests"]["storage"] == "10Gi"

    # Dedicated non-control Secret, ConfigMap INDEX_SERVICE_URL, intake/worker wiring, and sandbox template secretKeyRef.
    secrets_by_name = {doc["metadata"]["name"]: doc for doc in _load_yaml_docs("deploy/k8s/base/secret.example.yaml")}
    assert "eidos-factory-index-read-secrets" in secrets_by_name
    read_secret_keys = set(secrets_by_name["eidos-factory-index-read-secrets"]["stringData"])
    assert read_secret_keys == {"INDEX_READ_TOKEN"}
    assert "INDEX_READ_TOKEN" not in secrets_by_name["eidos-factory-control-secrets"]["stringData"]

    cfg_data = _load_yaml_docs("deploy/k8s/base/configmap.yaml")[0]["data"]
    assert cfg_data["INDEX_SERVICE_URL"] == "http://index-service.eidos-factory.svc.cluster.local:8081"

    intake_env = {
        e["name"]: e
        for e in _load_yaml_docs("deploy/k8s/base/intake.yaml")[1]["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert intake_env["INDEX_SERVICE_URL"]["valueFrom"]["configMapKeyRef"] == {
        "name": "eidos-factory-config",
        "key": "INDEX_SERVICE_URL",
    }

    worker_deploy = next(doc for doc in _load_yaml_docs("deploy/k8s/base/worker.yaml") if doc["kind"] == "Deployment")
    worker_c = worker_deploy["spec"]["template"]["spec"]["containers"][0]
    assert "--k8s-index-read-secret" in worker_c["args"]
    idx_secret_arg_pos = worker_c["args"].index("--k8s-index-read-secret")
    assert worker_c["args"][idx_secret_arg_pos + 1] == "eidos-factory-index-read-secrets"
    worker_env = {e["name"]: e for e in worker_c["env"]}
    assert worker_env["INDEX_SERVICE_URL"]["valueFrom"]["configMapKeyRef"] == {
        "name": "eidos-factory-config",
        "key": "INDEX_SERVICE_URL",
    }

    tpl_env = {
        e["name"]: e
        for e in _load_yaml_docs("deploy/k8s/base/worker-sandbox-template.yaml")[0]["template"]["spec"]["containers"][
            0
        ]["env"]
    }
    assert (
        tpl_env["EIDOS_FACTORY_INDEX_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == "eidos-factory-index-read-secrets"
    )
    assert tpl_env["EIDOS_FACTORY_INDEX_TOKEN"]["valueFrom"]["secretKeyRef"]["key"] == "INDEX_READ_TOKEN"

    # 3. Standalone Remote Index Only Compose & K8s overlay include postgres/migrate/index-service/console-api/console
    # and strictly EXCLUDE temporal, worker, intake, and LLM API keys.
    compose_idx = _load_yaml_docs("deploy/compose/docker-compose.index.yml")[0]
    assert set(compose_idx["services"]) == {"postgres", "migrate", "index-service", "console-api", "console"}
    for excluded in ("temporal", "temporal-ui", "worker", "intake"):
        assert excluded not in compose_idx["services"]
    assert "--mode" in compose_idx["services"]["console-api"]["command"]
    assert "index-only" in compose_idx["services"]["console-api"]["command"]
    assert compose_idx["services"]["console-api"]["environment"]["FACTORY_DEPLOYMENT_MODE"] == "index_only"
    assert "DATABASE_URL" not in compose_idx["services"]["index-service"]["environment"]
    assert "INDEX_READ_TOKEN" in compose_idx["services"]["index-service"]["environment"]
    assert {"index-snapshots:/snapshots", "index-models:/models"} <= set(
        compose_idx["services"]["index-service"]["volumes"]
    )
    for svc_name in ("migrate", "index-service", "console-api", "console"):
        svc = compose_idx["services"][svc_name]
        assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"]
    env_index_text = (REPO_ROOT / "deploy/compose/.env.index.example").read_text(encoding="utf-8")
    compose_idx_text = (REPO_ROOT / "deploy/compose/docker-compose.index.yml").read_text(encoding="utf-8")
    for forbidden_key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "TEMPORAL_ADDRESS"):
        assert forbidden_key not in env_index_text
        assert forbidden_key not in compose_idx_text

    # Full docker-compose.yml also wires snapshot/model volumes, INDEX_READ_TOKEN, and INDEX_SERVICE_URL.
    compose_full = _load_yaml_docs("deploy/compose/docker-compose.yml")[0]
    assert "DATABASE_URL" not in compose_full["services"]["index-service"]["environment"]
    assert "INDEX_READ_TOKEN" in compose_full["services"]["index-service"]["environment"]
    assert {"index-snapshots:/snapshots", "index-models:/models"} <= set(
        compose_full["services"]["index-service"]["volumes"]
    )
    for svc_name in ("intake", "worker", "console-api"):
        assert "INDEX_SERVICE_URL" in compose_full["services"][svc_name]["environment"]

    # K8s overlay deploy/k8s/overlays/index-only/kustomization.yaml
    overlay_kustom = _load_yaml_docs("deploy/k8s/overlays/index-only/kustomization.yaml")[0]
    assert overlay_kustom["resources"] == ["../../base"]
    base_kustom = _load_yaml_docs("deploy/k8s/base/kustomization.yaml")[0]
    base_objects: set[tuple[str, str, str]] = set()
    for rel_res in base_kustom["resources"]:
        for doc in _load_yaml_docs(f"deploy/k8s/base/{rel_res}"):
            base_objects.add((doc["apiVersion"], doc["kind"], doc["metadata"]["name"]))

    deleted_objects: set[tuple[str, str, str]] = set()
    patch_files: list[str] = []
    for entry in overlay_kustom["patches"]:
        if "path" in entry:
            patch_files.append(entry["path"])
        elif "patch" in entry:
            raw_patch = fast_yaml.safe_load(entry["patch"])
            assert isinstance(raw_patch, dict)
            patch_doc = cast(dict[str, Any], raw_patch)
            if patch_doc.get("$patch") == "delete":
                meta = patch_doc["metadata"]
                assert isinstance(meta, dict)
                target = (str(patch_doc["apiVersion"]), str(patch_doc["kind"]), str(meta["name"]))
                assert target in base_objects, f"Overlay delete patch targets missing base object: {target}"
                deleted_objects.add(target)

    effective_objects = base_objects - deleted_objects
    effective_kind_name = {(kind, name) for _, kind, name in effective_objects}
    assert {
        ("Namespace", "eidos-factory"),
        ("ConfigMap", "eidos-factory-config"),
        ("StatefulSet", "postgres"),
        ("Job", "eidos-factory-migrate"),
        ("Deployment", "index-service"),
        ("PersistentVolumeClaim", "index-service-data"),
        ("Deployment", "console-api"),
        ("Deployment", "console"),
    } <= effective_kind_name
    for excluded_name in ("temporal", "intake", "worker", "eidos-worker-sandbox"):
        assert all(name != excluded_name for _, name in effective_kind_name), excluded_name

    assert "patch-console-api-index-only.yaml" in patch_files
    console_api_patch = _load_yaml_docs("deploy/k8s/overlays/index-only/patch-console-api-index-only.yaml")[0]
    patch_container = console_api_patch["spec"]["template"]["spec"]["containers"][0]
    assert "--mode" in patch_container["args"] and "index-only" in patch_container["args"]
    patch_env = {e["name"]: e["value"] for e in patch_container["env"]}
    assert patch_env["FACTORY_DEPLOYMENT_MODE"] == "index_only"

    # 4. Sandbox runners exclude eidos/.cache from patch extraction, reject control Secrets, and never inject FACTORY_API_TOKEN.
    from factory_core.adapters.base import AdapterRequest
    from factory_core.adapters.goose import GooseAdapter
    from factory_core.runner.docker_runner import (
        DockerRunConfig,
        LocalDockerRunner,
        _sync_sandbox_worktree_to_host_clone,
    )
    from factory_core.runner.k8s_runner import K8sRunConfig, build_k8s_job_manifest

    with pytest.raises(ValidationError, match="FACTORY_API_TOKEN"):
        DockerRunConfig(index_service_url="http://index-service:8081", index_read_token_env="FACTORY_API_TOKEN")

    with pytest.raises(ValidationError, match="control"):
        K8sRunConfig(index_read_secret_name="eidos-factory-control-secrets")

    with tempfile.TemporaryDirectory(prefix="eidos-manifest-iso-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        sandbox_dir = tmp_path / "sandbox"
        host_dir = tmp_path / "host"
        (sandbox_dir / "eidos" / ".cache").mkdir(parents=True)
        (sandbox_dir / "eidos" / ".cache" / "index.db").write_bytes(b"SQLite format 3\x00dummy")
        (sandbox_dir / "src").mkdir(parents=True)
        (sandbox_dir / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
        host_dir.mkdir(parents=True)
        _sync_sandbox_worktree_to_host_clone(sandbox_dir, host_dir)
        assert not (host_dir / "eidos" / ".cache" / "index.db").exists()
        assert (host_dir / "src" / "app.py").is_file()

        adapter = GooseAdapter()
        req = AdapterRequest(
            prompt="Inspect specs",
            workspace=sandbox_dir,
            provider="anthropic",
            model="claude-sonnet-4-6",
            api_key_env="ANTHROPIC_API_KEY",
        )
        docker_runner = LocalDockerRunner(
            adapter,
            DockerRunConfig(
                index_service_url="http://index-service:8081",
                index_read_token_env="INDEX_READ_TOKEN",
                index_repo_id=1,
            ),
        )
        plan = docker_runner.plan_run(
            req,
            host_env={
                "ANTHROPIC_API_KEY": "sk-ant-test",
                "INDEX_READ_TOKEN": "idx-read-only-secret",
                "FACTORY_API_TOKEN": "admin-control-secret",
            },
            run_id="iso1234",
        )
        assert "EIDOS_FACTORY_URL" in plan.forwarded_env_keys
        assert "EIDOS_FACTORY_INDEX_TOKEN" in plan.forwarded_env_keys
        assert "FACTORY_API_TOKEN" not in plan.forwarded_env_keys

    k8s_cfg = K8sRunConfig(
        index_service_url="http://index-service:8081",
        index_read_secret_name="eidos-factory-index-read-secrets",
        index_repo_id=1,
    )
    job = build_k8s_job_manifest(
        req,
        config=k8s_cfg,
        adapter=adapter,
        job_name="eidos-iso-test",
        patch_nonce="0123456789abcdef",
    )
    job_pod_spec = job["spec"]["template"]["spec"]
    main_container = job_pod_spec["containers"][0]
    assert "envFrom" not in main_container
    main_env = {e["name"]: e for e in main_container["env"]}
    assert "FACTORY_API_TOKEN" not in main_env
    assert main_env["EIDOS_FACTORY_URL"]["value"] == "http://index-service:8081"
    assert main_env["EIDOS_FACTORY_INDEX_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == (
        "eidos-factory-index-read-secrets"
    )
    assert main_env["EIDOS_FACTORY_INDEX_TOKEN"]["valueFrom"]["secretKeyRef"]["key"] == "INDEX_READ_TOKEN"
    main_script = main_container["command"][2]
    assert "':(exclude)eidos/.cache' ':(exclude)eidos/.cache/**'" in main_script
    assert main_script.count("':(exclude)eidos/.cache'") >= 2

    seed_init = next(c for c in job_pod_spec["initContainers"] if c["name"] == "seed-index-snapshot")
    seed_env = {e["name"]: e for e in seed_init["env"]}
    assert "FACTORY_API_TOKEN" not in seed_env
    assert seed_env["EIDOS_FACTORY_INDEX_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == (
        "eidos-factory-index-read-secrets"
    )
    bypassed_cfg = k8s_cfg.model_copy(update={"index_read_secret_name": "eidos-factory-control-secrets"})
    with pytest.raises(ValueError, match="control"):
        build_k8s_job_manifest(
            req,
            config=bypassed_cfg,
            adapter=adapter,
            job_name="eidos-iso-test",
            patch_nonce="0123456789abcdef",
        )
