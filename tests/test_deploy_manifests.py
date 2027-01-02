"""Static structural and security checks on Dockerfiles, Compose, Kustomize manifests, CI workflows, docs, and devcontainer."""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any, cast

import fast_yaml
import orjson
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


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


def _assert_hardened_pod_spec(pod_spec: dict[str, Any], *, expected_uid: int, label: str) -> None:
    assert pod_spec.get("automountServiceAccountToken") is False, label
    pod_sc = pod_spec["securityContext"]
    assert pod_sc["runAsNonRoot"] is True, label
    assert pod_sc["runAsUser"] == expected_uid, label
    assert pod_sc["runAsGroup"] == expected_uid, label
    assert pod_sc["fsGroup"] == expected_uid, label
    assert pod_sc["seccompProfile"] == {"type": "RuntimeDefault"}, label

    for container in pod_spec["containers"]:
        assert "envFrom" not in container, (label, container["name"])
        c_sc = container["securityContext"]
        assert c_sc["allowPrivilegeEscalation"] is False, (label, container["name"])
        assert c_sc["readOnlyRootFilesystem"] is True, (label, container["name"])
        assert c_sc["capabilities"]["drop"] == ["ALL"], (label, container["name"])
        assert "requests" in container["resources"] and "limits" in container["resources"], (label, container["name"])

    for vol in pod_spec.get("volumes", []):
        if "emptyDir" in vol:
            assert isinstance(vol["emptyDir"], dict) and vol["emptyDir"].get("sizeLimit"), (
                f"Missing explicit sizeLimit on emptyDir '{vol['name']}' in {label}"
            )


def _strip_dockerfile_comments(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


@pytest.mark.invariant
def test_compose_and_kustomize_manifests_valid_and_isolated() -> None:
    """Verify INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION across Dockerfiles, Compose, Kustomize base + external-s3 overlay, and environment.json."""
    # 1. Python service Dockerfiles: Python 3.14, uv==0.13.13, UID 1000:1000, python -m <pkg>, direct ONNX on svc-embed and plain eidos-ai==1.4.0 in /opt/eidos on worker-indexer.
    python_dockerfiles = {
        "apps/api-index/Dockerfile": ("eidos-factory-api-index", 8081, "api_index"),
        "apps/svc-embed/Dockerfile": ("eidos-factory-svc-embed", 8082, "svc_embed"),
        "apps/worker-indexer/Dockerfile": ("eidos-factory-worker-indexer", 8083, "worker_indexer"),
    }
    for df_rel, (pkg_name, port, module_name) in python_dockerfiles.items():
        df_path = REPO_ROOT / df_rel
        assert df_path.is_file(), f"Missing Dockerfile: {df_rel}"
        df_text = _strip_dockerfile_comments(df_path.read_text(encoding="utf-8"))
        assert "FROM python:3.14-slim-bookworm" in df_text, df_rel
        assert "ARG UV_VERSION=0.13.13" in df_text, df_rel
        assert "USER 1000:1000" in df_text, df_rel
        assert f"--package {pkg_name}" in df_text, df_rel
        assert "--no-install-workspace" in df_text, df_rel
        assert "chown -R root:root /app" in df_text, df_rel
        assert "chmod -R a+rX,go-w /app" in df_text, df_rel
        assert "chown -R 1000:1000 /app" not in df_text, df_rel
        assert "makemigrations.sh" not in df_text, df_rel
        assert f"EXPOSE {port}" in df_text, df_rel
        assert f'"python", "-m", "{module_name}"' in df_text, df_rel
        assert "eidos-factory" not in df_text.split("CMD", 1)[-1], df_rel

    # api-index Dockerfile: strictly ZERO git, ZERO eidos-ai, ZERO ONNX; copies alembic/, migrate.sh only, and openapi.yaml.
    api_df = _strip_dockerfile_comments((REPO_ROOT / "apps/api-index/Dockerfile").read_text(encoding="utf-8"))
    assert "eidos-ai" not in api_df
    assert re.search(r"\bgit\b", api_df) is None
    assert "COPY apps/api-index/alembic apps/api-index/alembic" in api_df
    assert "COPY apps/api-index/scripts/migrate.sh apps/api-index/scripts/migrate.sh" in api_df
    assert "COPY apps/api-index/scripts apps/api-index/scripts" not in api_df
    assert "COPY apps/api-index/openapi.yaml apps/api-index/openapi.yaml" in api_df

    # svc-embed Dockerfile: direct ONNX runtime in app venv (ZERO eidos-ai / /opt/eidos wrapper); pre-creates /staging; copies openapi.yaml, ZERO alembic.
    embed_df = _strip_dockerfile_comments((REPO_ROOT / "apps/svc-embed/Dockerfile").read_text(encoding="utf-8"))
    assert "eidos-ai" not in embed_df
    assert "eidos-ai[semantic]" not in embed_df
    assert "/opt/eidos" not in embed_df
    assert "/staging" in embed_df
    assert "COPY apps/svc-embed/openapi.yaml apps/svc-embed/openapi.yaml" in embed_df
    assert "alembic" not in embed_df.lower()

    # worker-indexer Dockerfile: git + plain eidos-ai==1.4.0 (NO [semantic]) installed root-owned in /opt/eidos with root-owned /app before dropping to USER 1000:1000 (only /home/factory and /work writable); copies alembic/ & migrate.sh only.
    indexer_df = _strip_dockerfile_comments((REPO_ROOT / "apps/worker-indexer/Dockerfile").read_text(encoding="utf-8"))
    assert re.search(r"\bgit\b", indexer_df) is not None
    assert "eidos-ai[semantic]" not in indexer_df
    indexer_install = re.search(r'uv tool install\s+"?eidos-ai==1\.4\.0"?', indexer_df)
    assert indexer_install is not None
    assert "/opt/eidos/bin" in indexer_df
    user_pos = indexer_df.index("USER 1000:1000")
    assert indexer_install.start() < user_pos
    assert "chown -R root:root /app /opt/eidos" in indexer_df[:user_pos]
    assert "chmod -R a+rX,go-w /app /opt/eidos" in indexer_df[:user_pos]
    assert "chown -R 1000:1000 /home/factory /work" in indexer_df[:user_pos]
    assert "chown -R 1000:1000 /app" not in indexer_df
    assert "COPY apps/worker-indexer/alembic apps/worker-indexer/alembic" in indexer_df
    assert "COPY apps/worker-indexer/scripts/migrate.sh apps/worker-indexer/scripts/migrate.sh" in indexer_df
    assert "COPY apps/worker-indexer/scripts apps/worker-indexer/scripts" not in indexer_df

    # 1b. Per-service OpenAPI roots, autogenerated Alembic subfolder layout, and per-app scripts/ directories.
    assert (REPO_ROOT / "apps/api-index/openapi.yaml").is_file()
    assert (REPO_ROOT / "apps/svc-embed/openapi.yaml").is_file()
    assert not (REPO_ROOT / "apps/api-index/src/api_index/api/openapi.yaml").exists()
    assert not (REPO_ROOT / "apps/svc-embed/src/svc_embed/api/openapi.yaml").exists()

    for app_slug, expected_version_table in (
        ("api-index", "alembic_version_api_index"),
        ("worker-indexer", "alembic_version_worker_indexer"),
    ):
        alembic_dir = REPO_ROOT / "apps" / app_slug / "alembic"
        ini_path = alembic_dir / "alembic.ini"
        assert ini_path.is_file(), f"Missing per-service Alembic config: {ini_path}"
        ini_text = ini_path.read_text(encoding="utf-8")
        assert re.search(r"(?m)^script_location\s*=\s*%\(here\)s/migrations\s*$", ini_text) is not None, app_slug
        assert re.search(rf"(?m)^version_table\s*=\s*{expected_version_table}\s*$", ini_text) is not None, app_slug

        mig_dir = alembic_dir / "migrations"
        assert (mig_dir / "env.py").is_file(), app_slug
        assert (mig_dir / "script.py.mako").is_file(), app_slug
        assert (mig_dir / "versions" / "0001_initial.py").is_file(), app_slug
        assert not (alembic_dir / "env.py").exists(), app_slug
        assert not (alembic_dir / "script.py.mako").exists(), app_slug
        assert not (alembic_dir / "versions").exists(), app_slug
        assert list(alembic_dir.rglob("*.sql")) == [], f"Raw .sql migration files forbidden under {alembic_dir}"

        for script_name in ("migrate.sh", "makemigrations.sh"):
            script_path = REPO_ROOT / "apps" / app_slug / "scripts" / script_name
            assert script_path.is_file(), f"Missing script: {script_path}"
            assert (script_path.stat().st_mode & 0o111) != 0, f"Script must be executable: {script_path}"

    assert (REPO_ROOT / "apps/svc-embed/scripts/.gitkeep").is_file()
    assert (REPO_ROOT / "apps/web-console/scripts/.gitkeep").is_file()
    assert not (REPO_ROOT / "apps/svc-embed/alembic").exists(), "DB-free svc-embed must not own an alembic/ directory"
    assert not (REPO_ROOT / "packages/factory-core/alembic.ini").exists(), (
        "Table-free factory-core must not own alembic.ini"
    )

    # Web Console Dockerfile: Node 22 + pnpm 12.21.0 + single pnpm install + prune --prod + root-owned /app + UID 1000:1000 + custom server.mjs (zero react-router-serve).
    web_df = (REPO_ROOT / "apps/web-console/Dockerfile").read_text(encoding="utf-8")
    assert "FROM node:22-slim" in web_df
    assert "pnpm@12.21.0" in web_df
    assert web_df.count("pnpm install --frozen-lockfile") == 1
    assert "pnpm prune --prod" in web_df
    assert "--chown=root:root" in web_df
    assert "chmod -R a+rX,go-w /app" in web_df
    assert "USER 1000:1000" in web_df
    assert "EXPOSE 3000" in web_df
    assert "react-router-serve" not in web_df
    assert "COPY apps/web-console/server.mjs ./server.mjs" in web_df
    assert 'CMD ["node", "./server.mjs", "./build/server/index.js"]' in web_df
    assert "COPY apps/web-console/ ./" not in web_df
    assert "COPY apps/web-console/app ./app" in web_df

    # Root .dockerignore excludes host node_modules, virtualenvs, and local .env secrets (preserving *.example).
    root_dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    for pattern in (
        "apps/web-console/node_modules",
        ".venv",
        "deploy/compose/.env",
        "deploy/compose/.env.*",
        "!deploy/compose/.env.*.example",
        "apps/*/.env",
        "apps/*/.env.*",
        "!apps/*/.env.*.example",
        ".companion_repos",
    ):
        assert pattern in root_dockerignore

    # 2. Retired Compose & K8s manifests/overlays must not exist.
    for retired_rel in (
        "deploy/compose/docker-compose.yml",
        "deploy/compose/.env.example",
        "deploy/compose/docker-compose.index.yml",
        "deploy/compose/.env.index.example",
        "deploy/k8s/base/temporal.yaml",
        "deploy/k8s/base/intake.yaml",
        "deploy/k8s/base/worker.yaml",
        "deploy/k8s/base/worker-sandbox-template.yaml",
        "deploy/k8s/base/index-service.yaml",
        "deploy/k8s/base/console.yaml",
        "deploy/k8s/overlays/gvisor",
        "deploy/k8s/overlays/index-only",
    ):
        assert not (REPO_ROOT / retired_rel).exists(), f"Retired deploy path still exists: {retired_rel}"

    # 3. Validate all static YAML manifests under deploy/ parse cleanly (Helm Go templates are tested in test_helm_chart.py).
    deploy_dir = REPO_ROOT / "deploy"
    yaml_files = [
        p
        for p in (sorted(deploy_dir.rglob("*.yaml")) + sorted(deploy_dir.rglob("*.yml")))
        if "templates" not in p.relative_to(deploy_dir).parts
    ]
    assert yaml_files

    parsed: dict[str, list[dict[Any, Any]]] = {}
    for path in yaml_files:
        rel = str(path.relative_to(REPO_ROOT))
        raw_docs = [doc for doc in fast_yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc is not None]
        assert raw_docs, f"Empty YAML manifest: {rel}"
        if path.name == "patch-networkpolicy-external-s3.yaml":
            assert len(raw_docs) == 1 and isinstance(raw_docs[0], list), rel
            continue
        docs: list[dict[Any, Any]] = []
        for doc in raw_docs:
            assert isinstance(doc, dict), f"Non-mapping YAML document in {rel}"
            docs.append(doc)
        parsed[rel] = docs

    # 4. Split Docker Compose stacks: infra (PG 18 + RustFS UID 10001) & apps (migrate + 4 stateless services)
    # connected via shared network `eidos-factory` with zero cross-file `depends_on`.
    compose_infra = parsed["deploy/compose/docker-compose.infra.yml"][0]
    compose_apps = parsed["deploy/compose/docker-compose.apps.yml"][0]

    assert set(compose_infra["services"]) == {"postgres", "rustfs"}
    assert set(compose_infra["volumes"]) == {"postgres_data", "rustfs_data"}
    assert compose_infra["networks"] == {"eidos-factory": {"name": "eidos-factory"}}

    pg_svc = compose_infra["services"]["postgres"]
    assert pg_svc["image"] == "postgres:18-alpine"
    assert pg_svc["user"] == "70:70"
    assert pg_svc["read_only"] is True and pg_svc["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in pg_svc["security_opt"]
    assert pg_svc.get("mem_limit")
    assert "postgres_data:/var/lib/postgresql" in pg_svc["volumes"]
    assert "healthcheck" in pg_svc
    assert "eidos-factory" in pg_svc["networks"]

    rustfs_svc = compose_infra["services"]["rustfs"]
    assert rustfs_svc["image"] == "rustfs/rustfs:1.1.0"
    assert ":latest" not in rustfs_svc["image"]
    assert rustfs_svc["user"] == "10001:10001"
    assert {"127.0.0.1:9000:9000", "127.0.0.1:9001:9001"} <= set(rustfs_svc["ports"])
    assert rustfs_svc["environment"]["RUSTFS_ADDRESS"] == "0.0.0.0:9000"
    assert rustfs_svc["environment"]["RUSTFS_CONSOLE_ADDRESS"] == "0.0.0.0:9001"
    assert rustfs_svc["environment"]["RUSTFS_CONSOLE_ENABLE"] == "true"
    assert rustfs_svc["environment"]["RUSTFS_VOLUMES"] == "/data"
    assert "rustfs_data:/data" in rustfs_svc["volumes"]
    assert "eidos-factory" in rustfs_svc["networks"]
    assert "healthcheck" in rustfs_svc
    assert rustfs_svc["read_only"] is True and rustfs_svc["cap_drop"] == ["ALL"]
    assert rustfs_svc.get("mem_limit")

    expected_app_services = {
        "migrate-api-index",
        "migrate-worker-indexer",
        "api-index",
        "svc-embed",
        "model-seed",
        "worker-indexer",
        "web-console",
    }
    assert set(compose_apps["services"]) == expected_app_services
    assert set(compose_apps["volumes"]) == {"embed_models", "embed_seed_staging"}
    assert compose_apps["networks"] == {"eidos-factory": {"name": "eidos-factory"}}

    # Zero cross-file depends_on: every depends_on target inside docker-compose.apps.yml must exist in apps.yml.
    for svc_name, svc in compose_apps["services"].items():
        assert "eidos-factory" in svc.get("networks", []), svc_name
        deps = svc.get("depends_on", {})
        dep_names = set(deps.keys()) if isinstance(deps, dict) else set(deps)
        assert dep_names <= expected_app_services, (svc_name, dep_names)
        assert "postgres" not in dep_names and "rustfs" not in dep_names, (svc_name, dep_names)

    expected_compose_dfs = {
        "migrate-api-index": "apps/api-index/Dockerfile",
        "migrate-worker-indexer": "apps/worker-indexer/Dockerfile",
        "api-index": "apps/api-index/Dockerfile",
        "svc-embed": "apps/svc-embed/Dockerfile",
        "model-seed": "apps/svc-embed/Dockerfile",
        "worker-indexer": "apps/worker-indexer/Dockerfile",
        "web-console": "apps/web-console/Dockerfile",
    }
    for svc_name, expected_df in expected_compose_dfs.items():
        svc = compose_apps["services"][svc_name]
        assert svc["build"]["dockerfile"] == expected_df, svc_name
        assert svc["read_only"] is True, svc_name
        assert svc["cap_drop"] == ["ALL"], svc_name
        assert "no-new-privileges:true" in svc["security_opt"], svc_name
        assert svc.get("mem_limit"), svc_name

    for runtime_svc in ("api-index", "svc-embed", "worker-indexer", "web-console"):
        assert "healthcheck" in compose_apps["services"][runtime_svc], runtime_svc

    migrate_api_svc = compose_apps["services"]["migrate-api-index"]
    assert migrate_api_svc["restart"] == "no"
    assert "depends_on" not in migrate_api_svc
    assert migrate_api_svc["command"] == ["/app/apps/api-index/scripts/migrate.sh"]
    assert "S3_AUTO_CREATE_BUCKET" in migrate_api_svc["environment"]
    assert "S3_TIMEOUT_SECONDS" in migrate_api_svc["environment"]
    assert "S3_SESSION_TOKEN" in migrate_api_svc["environment"]

    migrate_worker_svc = compose_apps["services"]["migrate-worker-indexer"]
    assert migrate_worker_svc["restart"] == "no"
    assert "depends_on" not in migrate_worker_svc
    assert migrate_worker_svc["command"] == ["/app/apps/worker-indexer/scripts/migrate.sh"]

    api_svc = compose_apps["services"]["api-index"]
    assert api_svc["command"][:3] == ["python", "-m", "api_index"]
    assert api_svc["depends_on"]["migrate-api-index"]["condition"] == "service_completed_successfully"
    assert api_svc["depends_on"]["migrate-worker-indexer"]["condition"] == "service_completed_successfully"
    assert ":?" in api_svc["environment"]["DATABASE_URL"]
    assert ":?" in api_svc["environment"]["ADMIN_API_TOKEN"]
    assert ":?" in api_svc["environment"]["EMBED_INTERNAL_TOKEN"]
    assert "http://svc-embed:8082" in api_svc["environment"]["EMBED_SERVICE_URL"]
    assert "35" in str(api_svc["environment"]["EMBED_PROXY_TIMEOUT_SECONDS"])
    assert api_svc["environment"]["S3_BUCKET"] == "${S3_BUCKET:-eidos-factory}"
    assert "S3_FORCE_PATH_STYLE" in api_svc["environment"]
    assert {
        "DB_POOL_SIZE",
        "DB_MAX_OVERFLOW",
        "DB_POOL_RECYCLE",
        "S3_TIMEOUT_SECONDS",
        "S3_SESSION_TOKEN",
        "API_INDEX_TRUST_PROXY_HEADERS",
    } <= set(api_svc["environment"])
    assert "API_INDEX_ALLOW_PRIVATE_CLONE_HOSTS" in api_svc["environment"]
    assert "API_INDEX_ALLOW_LOOPBACK_CLONE_HOSTS" in api_svc["environment"]
    assert "PORTAL_SIGNING_SECRET" in api_svc["environment"]
    assert "3600" in str(api_svc["environment"]["PORTAL_TICKET_TTL_SECONDS"])
    assert "ALLOWED_SECRET_FILE_DIRS" in api_svc["environment"]
    assert "GITHUB_TOKEN" not in api_svc["environment"] and "GITLAB_TOKEN" not in api_svc["environment"]

    embed_svc = compose_apps["services"]["svc-embed"]
    assert embed_svc["command"][:3] == ["python", "-m", "svc_embed"]
    assert embed_svc.get("stop_grace_period") == "45s"
    assert "DATABASE_URL" not in embed_svc["environment"]
    assert "PORTAL_SIGNING_SECRET" not in embed_svc["environment"]
    assert ":?" in embed_svc["environment"]["EMBED_INTERNAL_TOKEN"]
    assert "30" in str(embed_svc["environment"]["EMBED_REQUEST_TIMEOUT_SECONDS"])
    assert {
        "EMBED_ONNX_INTRA_OP_THREADS",
        "EMBED_MODEL_SYNC_RETRY_SECONDS",
        "S3_TIMEOUT_SECONDS",
        "S3_SESSION_TOKEN",
    } <= set(embed_svc["environment"])
    assert "HF_HUB_OFFLINE" in embed_svc["environment"]
    assert embed_svc["environment"]["EMBED_BACKEND"] == "${EMBED_BACKEND:-harrier}"
    optional_openai_compat_vars = {
        "EMBED_BACKEND",
        "EMBED_UPSTREAM_URL",
        "EMBED_UPSTREAM_MODEL",
        "EMBED_UPSTREAM_API_KEY",
        "EMBED_UPSTREAM_API_KEY_HEADER",
        "EMBED_UPSTREAM_DIMENSIONS",
        "EMBED_UPSTREAM_ENCODING_FORMAT",
        "EMBED_UPSTREAM_MAX_CONCURRENCY",
        "EMBED_QUERY_PREFIX",
        "EMBED_DOC_PREFIX",
    }
    assert optional_openai_compat_vars <= set(embed_svc["environment"])
    for opt_var in optional_openai_compat_vars:
        assert ":?" not in str(embed_svc["environment"][opt_var]), opt_var
    for other_svc_name, other_svc in compose_apps["services"].items():
        if other_svc_name != "svc-embed":
            assert "EMBED_UPSTREAM_API_KEY" not in other_svc["environment"], other_svc_name
    assert any(":/models" in vol for vol in embed_svc["volumes"])

    seed_svc = compose_apps["services"]["model-seed"]
    assert seed_svc["profiles"] == ["model-seed"]
    assert seed_svc["restart"] == "no"
    assert seed_svc["entrypoint"] == ["python", "-m", "svc_embed.services.model_seed"]
    assert seed_svc["command"] == []
    assert "DATABASE_URL" not in seed_svc["environment"]
    assert "ADMIN_API_TOKEN" not in seed_svc["environment"]
    assert "EMBED_INTERNAL_TOKEN" not in seed_svc["environment"]
    assert "embed_seed_staging:/staging" in seed_svc["volumes"]
    assert not any(str(t).startswith("/staging") for t in seed_svc.get("tmpfs", []))

    indexer_svc = compose_apps["services"]["worker-indexer"]
    assert indexer_svc["command"][:3] == ["python", "-m", "worker_indexer"]
    assert indexer_svc["depends_on"]["migrate-api-index"]["condition"] == "service_completed_successfully"
    assert indexer_svc["depends_on"]["migrate-worker-indexer"]["condition"] == "service_completed_successfully"
    assert ":?" in indexer_svc["environment"]["DATABASE_URL"]
    assert ":?" in indexer_svc["environment"]["EMBED_INTERNAL_TOKEN"]
    assert "http://svc-embed:8082" in indexer_svc["environment"]["EMBED_SERVICE_URL"]
    assert "S3_FORCE_PATH_STYLE" in indexer_svc["environment"]
    assert "120" in str(indexer_svc["environment"]["INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS"])
    assert "PORTAL_SIGNING_SECRET" not in indexer_svc["environment"]
    assert "ALLOWED_SECRET_FILE_DIRS" in indexer_svc["environment"]
    assert {
        "DB_POOL_SIZE",
        "DB_MAX_OVERFLOW",
        "DB_POOL_RECYCLE",
        "S3_TIMEOUT_SECONDS",
        "S3_SESSION_TOKEN",
        "INDEXER_MAX_MATCHED_BRANCHES_PER_REPO",
        "INDEXER_DISCOVERY_ENABLED",
        "INDEXER_DISCOVERY_TICK_SECONDS",
        "INDEXER_DISCOVERY_CONCURRENCY",
        "INDEXER_DISCOVERY_HTTP_TIMEOUT_SECONDS",
        "INDEXER_DISCOVERY_MAX_PAGES",
        "INDEXER_DISCOVERY_BASE_BACKOFF_SECONDS",
        "INDEXER_DISCOVERY_MAX_BACKOFF_SECONDS",
        "INDEXER_ALLOW_PRIVATE_CLONE_HOSTS",
        "INDEXER_ALLOW_LOOPBACK_CLONE_HOSTS",
    } <= set(indexer_svc["environment"])
    # M20: webhook verification secrets belong strictly on api-index, never worker-indexer.
    assert "GITHUB_WEBHOOK_SECRET" not in indexer_svc["environment"]
    assert "GITLAB_WEBHOOK_TOKEN" not in indexer_svc["environment"]
    assert any(str(t).startswith("/work:") and "size=" in str(t) for t in indexer_svc.get("tmpfs", []))

    web_svc = compose_apps["services"]["web-console"]
    assert "DATABASE_URL" not in web_svc["environment"]
    assert "ADMIN_API_TOKEN" not in web_svc["environment"]
    assert "PORTAL_SIGNING_SECRET" not in web_svc["environment"]
    assert "GITHUB_TOKEN" not in web_svc["environment"] and "GITLAB_TOKEN" not in web_svc["environment"]
    assert web_svc["environment"]["API_INDEX_URL"] == "http://api-index:8081"
    assert ":?" in web_svc["environment"]["CONSOLE_SESSION_SECRET"]
    assert "CONSOLE_PUBLIC_ORIGIN" in web_svc["environment"]
    assert "CONSOLE_TRUST_PROXY_HEADERS" in web_svc["environment"]

    env_infra_example = (REPO_ROOT / "deploy/compose/.env.infra.example").read_text(encoding="utf-8")
    for required_var in (
        "POSTGRES_USER=",
        "POSTGRES_PASSWORD=",
        "POSTGRES_DB=",
        "RUSTFS_ACCESS_KEY=",
        "RUSTFS_SECRET_KEY=",
    ):
        assert required_var in env_infra_example

    env_apps_example = (REPO_ROOT / "deploy/compose/.env.apps.example").read_text(encoding="utf-8")
    for required_var in (
        "DATABASE_URL=",
        "S3_ACCESS_KEY_ID=",
        "S3_SECRET_ACCESS_KEY=",
        "S3_BUCKET=eidos-factory",
        "S3_FORCE_PATH_STYLE=true",
        "ADMIN_API_TOKEN=",
        "PORTAL_SIGNING_SECRET=",
        "PORTAL_TICKET_TTL_SECONDS=3600",
        "EMBED_INTERNAL_TOKEN=",
        "EMBED_PROXY_TIMEOUT_SECONDS=35",
        "EMBED_REQUEST_TIMEOUT_SECONDS=30",
        "INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS=120",
        "HF_HUB_OFFLINE=1",
        "EMBED_MODEL_S3_PREFIX=models/harrier-oss-v1-0.6b/quantized",
        "ALLOWED_SECRET_FILE_DIRS=",
        "CONSOLE_SESSION_SECRET=",
        "CONSOLE_PUBLIC_ORIGIN=",
    ):
        assert required_var in env_apps_example

    compose_doc = (REPO_ROOT / "docs/src/how-to/deploy-compose.md").read_text(encoding="utf-8")
    assert "http://127.0.0.1:9001/rustfs/console/" in compose_doc

    # 4b. Per-service standalone config/.env.example templates exist and enforce DB/secret trust boundaries.
    def _parse_env_keys(rel_path: str) -> set[str]:
        path = REPO_ROOT / rel_path
        assert path.is_file(), f"Missing service env template: {rel_path}"
        keys: set[str] = set()
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            keys.add(line.split("=", 1)[0].strip())
        return keys

    api_env_text = (REPO_ROOT / "apps/api-index/config/.env.example").read_text(encoding="utf-8")
    assert "HKDF" not in api_env_text and "HMAC-SHA256" in api_env_text
    api_env_example = _parse_env_keys("apps/api-index/config/.env.example")
    assert {
        "DATABASE_URL",
        "ADMIN_API_TOKEN",
        "EMBED_INTERNAL_TOKEN",
        "EMBED_PROXY_TIMEOUT_SECONDS",
        "PORTAL_TICKET_TTL_SECONDS",
    } <= api_env_example
    assert "GITHUB_TOKEN" not in api_env_example and "GITLAB_TOKEN" not in api_env_example

    embed_env_example = _parse_env_keys("apps/svc-embed/config/.env.example")
    assert {"EMBED_INTERNAL_TOKEN", "EMBED_REQUEST_TIMEOUT_SECONDS"} <= embed_env_example
    assert "DATABASE_URL" not in embed_env_example
    assert "ADMIN_API_TOKEN" not in embed_env_example
    assert "PORTAL_SIGNING_SECRET" not in embed_env_example
    assert "GITHUB_TOKEN" not in embed_env_example and "GITLAB_TOKEN" not in embed_env_example

    indexer_env_example = _parse_env_keys("apps/worker-indexer/config/.env.example")
    assert {
        "DATABASE_URL",
        "EMBED_INTERNAL_TOKEN",
        "INDEXER_MAX_CONCURRENCY",
        "INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS",
    } <= indexer_env_example
    assert "PORTAL_SIGNING_SECRET" not in indexer_env_example

    web_env_example = _parse_env_keys("apps/web-console/config/.env.example")
    assert {"API_INDEX_URL", "CONSOLE_SESSION_SECRET", "CONSOLE_COOKIE_SECURE", "PORT"} <= web_env_example
    assert "DATABASE_URL" not in web_env_example
    assert "ADMIN_API_TOKEN" not in web_env_example
    assert "PORTAL_SIGNING_SECRET" not in web_env_example
    assert "GITHUB_TOKEN" not in web_env_example and "GITLAB_TOKEN" not in web_env_example

    # 5. Kubernetes base manifests: Kustomization, Deployments, HPA, PDB, StatefulSets, Jobs, SecurityContexts, Secrets.
    base_kustom = parsed["deploy/k8s/base/kustomization.yaml"][0]
    expected_base_resources = {
        "namespace.yaml",
        "configmap.yaml",
        "postgres.yaml",
        "rustfs.yaml",
        "migrate-job.yaml",
        "model-seed-job.yaml",
        "api-index.yaml",
        "svc-embed.yaml",
        "worker-indexer.yaml",
        "web-console.yaml",
        "networkpolicy.yaml",
    }
    assert set(base_kustom["resources"]) == expected_base_resources

    # Postgres StatefulSet (UID 70, PG 18, PGDATA=/var/lib/postgresql/18/docker)
    pg_k8s = parsed["deploy/k8s/base/postgres.yaml"][1]["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(pg_k8s, expected_uid=70, label="postgres")
    pg_c = pg_k8s["containers"][0]
    assert pg_c["image"] == "postgres:18-alpine"
    pg_env = {e["name"]: e.get("value") for e in pg_c["env"]}
    assert pg_env["PGDATA"] == "/var/lib/postgresql/18/docker"
    assert any(m["mountPath"] == "/var/lib/postgresql" for m in pg_c["volumeMounts"])

    # RustFS StatefulSet (UID/GID/fsGroup 10001, ports 9000/9001, PVC /data)
    rustfs_docs = parsed["deploy/k8s/base/rustfs.yaml"]
    rustfs_svc_ports = {p["port"] for p in rustfs_docs[0]["spec"]["ports"]}
    assert rustfs_svc_ports == {9000, 9001}
    rustfs_sts = rustfs_docs[1]
    assert rustfs_sts["kind"] == "StatefulSet"
    rustfs_k8s = rustfs_sts["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(rustfs_k8s, expected_uid=10001, label="rustfs")
    assert rustfs_k8s["containers"][0]["image"] == "rustfs/rustfs:1.1.0"
    assert ":latest" not in rustfs_k8s["containers"][0]["image"]
    assert any(m["mountPath"] == "/data" for m in rustfs_k8s["containers"][0]["volumeMounts"])
    assert rustfs_sts["spec"]["volumeClaimTemplates"][0]["metadata"]["name"] == "data"

    # Migrate Jobs (independent per-service api-index + worker-indexer migration Jobs with H17 bounds & H18 S3_AUTO_CREATE_BUCKET)
    migrate_jobs = {doc["metadata"]["name"]: doc for doc in parsed["deploy/k8s/base/migrate-job.yaml"]}
    assert set(migrate_jobs) == {"eidos-factory-migrate-api-index", "eidos-factory-migrate-worker-indexer"}

    mig_api_job = migrate_jobs["eidos-factory-migrate-api-index"]
    assert mig_api_job["spec"]["activeDeadlineSeconds"] == 600
    assert mig_api_job["spec"]["ttlSecondsAfterFinished"] == 86400
    assert mig_api_job["spec"]["template"]["metadata"]["labels"] == {
        "app": "migrate",
        "app.kubernetes.io/component": "migration",
    }
    mig_api_spec = mig_api_job["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(mig_api_spec, expected_uid=1000, label="migrate-api-index")
    assert mig_api_spec["containers"][0]["image"].endswith("/api-index:0.1")
    assert mig_api_spec["containers"][0]["command"] == ["/app/apps/api-index/scripts/migrate.sh"]
    mig_api_env_names = {e["name"] for e in mig_api_spec["containers"][0]["env"]}
    assert {"S3_AUTO_CREATE_BUCKET", "S3_TIMEOUT_SECONDS", "S3_SESSION_TOKEN"} <= mig_api_env_names

    mig_worker_job = migrate_jobs["eidos-factory-migrate-worker-indexer"]
    assert mig_worker_job["spec"]["activeDeadlineSeconds"] == 600
    assert mig_worker_job["spec"]["ttlSecondsAfterFinished"] == 86400
    assert mig_worker_job["spec"]["template"]["metadata"]["labels"] == {
        "app": "migrate",
        "app.kubernetes.io/component": "migration",
    }
    mig_worker_spec = mig_worker_job["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(mig_worker_spec, expected_uid=1000, label="migrate-worker-indexer")
    assert mig_worker_spec["containers"][0]["image"].endswith("/worker-indexer:0.1")
    assert mig_worker_spec["containers"][0]["command"] == ["/app/apps/worker-indexer/scripts/migrate.sh"]

    # Model-seed Job (one-shot Harrier ONNX seeder, zero DB/embed/admin secrets, H17 bounds)
    seed_job = parsed["deploy/k8s/base/model-seed-job.yaml"][0]
    assert seed_job["kind"] == "Job"
    assert seed_job["metadata"]["name"] == "eidos-factory-model-seed"
    assert seed_job["spec"]["activeDeadlineSeconds"] == 1800
    assert seed_job["spec"]["ttlSecondsAfterFinished"] == 86400
    assert seed_job["spec"]["template"]["metadata"]["labels"] == {
        "app": "model-seed",
        "app.kubernetes.io/component": "model-seed",
    }
    seed_spec = seed_job["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(seed_spec, expected_uid=1000, label="model-seed")
    seed_c = seed_spec["containers"][0]
    assert seed_c["image"].endswith("/svc-embed:0.1")
    assert seed_c["args"] == ["python", "-m", "svc_embed.services.model_seed"]
    seed_env_names = {e["name"] for e in seed_c["env"]}
    assert {"EMBED_MODEL_S3_PREFIX", "EIDOS_SEMANTIC_VARIANT", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"} <= (
        seed_env_names
    )
    assert "DATABASE_URL" not in seed_env_names
    assert "EMBED_INTERNAL_TOKEN" not in seed_env_names
    assert "ADMIN_API_TOKEN" not in seed_env_names
    seed_secret_names = {
        e["valueFrom"]["secretKeyRef"]["name"]
        for e in seed_c["env"]
        if isinstance(e.get("valueFrom"), dict) and "secretKeyRef" in e["valueFrom"]
    }
    assert seed_secret_names == {"eidos-factory-storage-secrets"}
    assert any(m["mountPath"] == "/staging" for m in seed_c["volumeMounts"])
    seed_vols = {v["name"]: v for v in seed_spec["volumes"]}
    assert seed_vols["staging"]["emptyDir"]["sizeLimit"] == "6Gi"

    # api-index: Deployment (replicas>=2, /healthz + /readyz, zero Forge PATs), HPA, PDB
    api_docs = {doc["kind"]: doc for doc in parsed["deploy/k8s/base/api-index.yaml"]}
    assert {"Service", "Deployment", "HorizontalPodAutoscaler", "PodDisruptionBudget"} == set(api_docs)
    assert api_docs["Deployment"]["spec"]["replicas"] >= 2
    api_pod = api_docs["Deployment"]["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(api_pod, expected_uid=1000, label="api-index")
    api_c = api_pod["containers"][0]
    assert api_c["args"][:3] == ["python", "-m", "api_index"]
    assert api_c["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert api_c["livenessProbe"]["timeoutSeconds"] >= 5
    assert api_c["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert api_c["readinessProbe"]["timeoutSeconds"] >= 5
    api_env_map = {e["name"]: e for e in api_c["env"]}
    api_env_names = set(api_env_map)
    assert {
        "DATABASE_URL",
        "ADMIN_API_TOKEN",
        "EMBED_SERVICE_URL",
        "EMBED_INTERNAL_TOKEN",
        "API_INDEX_ALLOW_PRIVATE_CLONE_HOSTS",
        "API_INDEX_ALLOW_LOOPBACK_CLONE_HOSTS",
        "PORTAL_SIGNING_SECRET",
        "PORTAL_TICKET_TTL_SECONDS",
        "ALLOWED_SECRET_FILE_DIRS",
    } <= api_env_names
    assert "GITHUB_TOKEN" not in api_env_names and "GITLAB_TOKEN" not in api_env_names
    assert api_env_map["PORTAL_SIGNING_SECRET"]["valueFrom"]["secretKeyRef"] == {
        "name": "eidos-factory-api-secrets",
        "key": "PORTAL_SIGNING_SECRET",
        "optional": True,
    }
    assert api_env_map["PORTAL_TICKET_TTL_SECONDS"]["valueFrom"]["configMapKeyRef"] == {
        "name": "eidos-factory-config",
        "key": "PORTAL_TICKET_TTL_SECONDS",
    }
    cm_data = parsed["deploy/k8s/base/configmap.yaml"][0]["data"]
    assert "POSTGRES_HOST" not in cm_data
    assert "POSTGRES_PORT" not in cm_data
    assert "S3_PUBLIC_ENDPOINT_URL" not in cm_data
    assert cm_data["S3_AUTO_CREATE_BUCKET"] == "true"
    assert cm_data["EMBED_BACKEND"] == "harrier"
    assert {
        "DB_POOL_SIZE",
        "DB_MAX_OVERFLOW",
        "DB_POOL_RECYCLE",
        "S3_TIMEOUT_SECONDS",
        "EMBED_ONNX_INTRA_OP_THREADS",
        "EMBED_MODEL_SYNC_RETRY_SECONDS",
        "EMBED_SEED_STORAGE_WAIT_SECONDS",
        "API_INDEX_ALLOW_PRIVATE_CLONE_HOSTS",
        "API_INDEX_ALLOW_LOOPBACK_CLONE_HOSTS",
        "API_INDEX_TRUST_PROXY_HEADERS",
        "CONSOLE_TRUST_PROXY_HEADERS",
        "INDEXER_MAX_MATCHED_BRANCHES_PER_REPO",
        "INDEXER_DISCOVERY_ENABLED",
        "INDEXER_DISCOVERY_TICK_SECONDS",
        "INDEXER_DISCOVERY_CONCURRENCY",
        "INDEXER_DISCOVERY_HTTP_TIMEOUT_SECONDS",
        "INDEXER_DISCOVERY_MAX_PAGES",
        "INDEXER_DISCOVERY_BASE_BACKOFF_SECONDS",
        "INDEXER_DISCOVERY_MAX_BACKOFF_SECONDS",
        "INDEXER_ALLOW_PRIVATE_CLONE_HOSTS",
        "INDEXER_ALLOW_LOOPBACK_CLONE_HOSTS",
    } <= set(cm_data)
    assert cm_data["PORTAL_TICKET_TTL_SECONDS"] == "3600"
    assert cm_data["INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS"] == "120"
    assert "CONSOLE_PUBLIC_ORIGIN" in cm_data
    assert cm_data["ALLOWED_SECRET_FILE_DIRS"] == "/var/run/secrets/eidos-factory/github-app"
    assert cm_data["S3_BUCKET"] == "eidos-factory"
    assert cm_data["EMBED_MODEL_S3_PREFIX"]
    assert api_env_map["ALLOWED_SECRET_FILE_DIRS"]["valueFrom"]["configMapKeyRef"] == {
        "name": "eidos-factory-config",
        "key": "ALLOWED_SECRET_FILE_DIRS",
    }
    assert api_env_map["EMBED_PROXY_TIMEOUT_SECONDS"]["valueFrom"]["configMapKeyRef"]["key"] == (
        "EMBED_PROXY_TIMEOUT_SECONDS"
    )
    assert int(cm_data["EMBED_PROXY_TIMEOUT_SECONDS"]) > int(cm_data["EMBED_REQUEST_TIMEOUT_SECONDS"])

    # svc-embed: Deployment (ZERO DATABASE_URL, ZERO PORTAL_SIGNING_SECRET, HF_HUB_OFFLINE=1, C3 startupProbe + M35 preStop/grace, M22 non-optional S3 secrets, /models cache), HPA, PDB
    embed_docs = {doc["kind"]: doc for doc in parsed["deploy/k8s/base/svc-embed.yaml"]}
    assert {"Service", "Deployment", "HorizontalPodAutoscaler", "PodDisruptionBudget"} == set(embed_docs)
    embed_pod = embed_docs["Deployment"]["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(embed_pod, expected_uid=1000, label="svc-embed")
    assert embed_pod["terminationGracePeriodSeconds"] == 45
    embed_c = embed_pod["containers"][0]
    assert embed_c["args"][:3] == ["python", "-m", "svc_embed"]
    assert embed_c["lifecycle"]["preStop"]["exec"]["command"] == ["sh", "-c", "sleep 5"]
    assert embed_c["startupProbe"]["httpGet"]["path"] == "/healthz"
    assert embed_c["startupProbe"]["failureThreshold"] >= 30
    assert embed_c["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert embed_c["livenessProbe"]["timeoutSeconds"] >= 5
    assert embed_c["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert embed_c["readinessProbe"]["timeoutSeconds"] >= 5
    embed_env_map = {e["name"]: e for e in embed_c["env"]}
    embed_env_names = set(embed_env_map)
    assert "DATABASE_URL" not in embed_env_names
    assert "PORTAL_SIGNING_SECRET" not in embed_env_names
    assert "EMBED_INTERNAL_TOKEN" in embed_env_names
    assert embed_env_map["HF_HUB_OFFLINE"]["value"] == "1"
    # M22: Harrier base manifest must require S3 storage secrets (never optional: true).
    for s3_key in ("S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"):
        assert embed_env_map[s3_key]["valueFrom"]["secretKeyRef"].get("optional") is not True, s3_key
    embed_secret_names = {
        e["valueFrom"]["secretKeyRef"]["name"]
        for e in embed_c["env"]
        if isinstance(e.get("valueFrom"), dict) and "secretKeyRef" in e["valueFrom"]
    }
    assert "eidos-factory-db-secrets" not in embed_secret_names
    assert "eidos-factory-api-secrets" not in embed_secret_names
    assert any(m["mountPath"] == "/models" for m in embed_c["volumeMounts"])
    embed_vols = {v["name"]: v for v in embed_pod["volumes"]}
    assert embed_vols["models"]["emptyDir"]["sizeLimit"] == "6Gi"

    # worker-indexer: Deployment (/healthz + /readyz, /work mount, ZERO PORTAL_SIGNING_SECRET, optional 0444/292 GitHub App Secret), HPA, PDB
    indexer_docs = {doc["kind"]: doc for doc in parsed["deploy/k8s/base/worker-indexer.yaml"]}
    assert {"Service", "Deployment", "HorizontalPodAutoscaler", "PodDisruptionBudget"} == set(indexer_docs)
    indexer_pod = indexer_docs["Deployment"]["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(indexer_pod, expected_uid=1000, label="worker-indexer")
    indexer_c = indexer_pod["containers"][0]
    assert indexer_c["args"][:3] == ["python", "-m", "worker_indexer"]
    assert indexer_c["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert indexer_c["livenessProbe"]["timeoutSeconds"] >= 5
    assert indexer_c["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert indexer_c["readinessProbe"]["timeoutSeconds"] >= 5
    indexer_env_map = {e["name"]: e for e in indexer_c["env"]}
    indexer_env_names = set(indexer_env_map)
    assert {
        "INDEXER_MAX_MATCHED_BRANCHES_PER_REPO",
        "INDEXER_DISCOVERY_ENABLED",
        "INDEXER_DISCOVERY_TICK_SECONDS",
        "INDEXER_DISCOVERY_CONCURRENCY",
        "INDEXER_DISCOVERY_HTTP_TIMEOUT_SECONDS",
        "INDEXER_DISCOVERY_MAX_PAGES",
        "INDEXER_DISCOVERY_BASE_BACKOFF_SECONDS",
        "INDEXER_DISCOVERY_MAX_BACKOFF_SECONDS",
        "INDEXER_ALLOW_PRIVATE_CLONE_HOSTS",
        "INDEXER_ALLOW_LOOPBACK_CLONE_HOSTS",
    } <= indexer_env_names
    # M20: webhook secrets belong strictly on api-index, never worker-indexer.
    assert "GITHUB_WEBHOOK_SECRET" not in indexer_env_names
    assert "GITLAB_WEBHOOK_TOKEN" not in indexer_env_names
    assert "PORTAL_SIGNING_SECRET" not in indexer_env_map
    assert indexer_env_map["INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS"]["valueFrom"]["configMapKeyRef"] == {
        "name": "eidos-factory-config",
        "key": "INDEXER_PORTAL_BUILD_TIMEOUT_SECONDS",
    }
    indexer_secret_names = {
        e["valueFrom"]["secretKeyRef"]["name"]
        for e in indexer_c["env"]
        if isinstance(e.get("valueFrom"), dict) and "secretKeyRef" in e["valueFrom"]
    }
    assert "eidos-factory-api-secrets" not in indexer_secret_names
    assert any(m["mountPath"] == "/work" for m in indexer_c["volumeMounts"])
    assert "ALLOWED_SECRET_FILE_DIRS" in indexer_env_map
    assert indexer_env_map["ALLOWED_SECRET_FILE_DIRS"]["valueFrom"]["configMapKeyRef"] == {
        "name": "eidos-factory-config",
        "key": "ALLOWED_SECRET_FILE_DIRS",
    }
    gh_app_mount = next(
        (m for m in indexer_c["volumeMounts"] if m["mountPath"] == "/var/run/secrets/eidos-factory/github-app"),
        None,
    )
    assert gh_app_mount is not None and gh_app_mount.get("readOnly") is True
    gh_app_vol = next((v for v in indexer_pod.get("volumes", []) if v["name"] == gh_app_mount["name"]), None)
    assert gh_app_vol is not None
    assert gh_app_vol["secret"]["secretName"] == "eidos-factory-github-app-secrets"
    assert gh_app_vol["secret"]["defaultMode"] == 292
    assert gh_app_vol["secret"]["optional"] is True

    # web-console: Deployment (ZERO DATABASE_URL, ZERO Forge/admin/portal secrets), PDB
    web_docs = {doc["kind"]: doc for doc in parsed["deploy/k8s/base/web-console.yaml"]}
    assert {"Service", "Deployment", "PodDisruptionBudget"} == set(web_docs)
    web_pod = web_docs["Deployment"]["spec"]["template"]["spec"]
    _assert_hardened_pod_spec(web_pod, expected_uid=1000, label="web-console")
    web_c = web_pod["containers"][0]
    assert web_c["livenessProbe"]["timeoutSeconds"] >= 5
    assert web_c["readinessProbe"]["timeoutSeconds"] >= 5
    web_env_names = {e["name"] for e in web_c["env"]}
    assert {"API_INDEX_URL", "CONSOLE_SESSION_SECRET", "CONSOLE_PUBLIC_ORIGIN"} <= web_env_names
    assert "DATABASE_URL" not in web_env_names
    assert "ADMIN_API_TOKEN" not in web_env_names
    assert "PORTAL_SIGNING_SECRET" not in web_env_names
    assert "GITHUB_TOKEN" not in web_env_names and "GITLAB_TOKEN" not in web_env_names
    web_secret_names = {
        e["valueFrom"]["secretKeyRef"]["name"]
        for e in web_c["env"]
        if isinstance(e.get("valueFrom"), dict) and "secretKeyRef" in e["valueFrom"]
    }
    assert web_secret_names == {"eidos-factory-console-secrets"}

    # eidos-factory-github-app-secrets must NEVER be mounted or referenced on api-index, svc-embed, or web-console.
    for isolated_label, isolated_pod in (("api-index", api_pod), ("svc-embed", embed_pod), ("web-console", web_pod)):
        vol_secret_names = {
            vol["secret"]["secretName"]
            for vol in isolated_pod.get("volumes", [])
            if isinstance(vol.get("secret"), dict) and "secretName" in vol["secret"]
        }
        assert "eidos-factory-github-app-secrets" not in vol_secret_names, isolated_label
        env_secret_names = {
            e["valueFrom"]["secretKeyRef"]["name"]
            for container in isolated_pod["containers"]
            for e in container.get("env", [])
            if isinstance(e.get("valueFrom"), dict) and "secretKeyRef" in e["valueFrom"]
        }
        assert "eidos-factory-github-app-secrets" not in env_secret_names, isolated_label

    # Partitioned Secrets example never leaks DB secrets into embed/console or PORTAL_SIGNING_SECRET outside api-secrets.
    secrets_by_name = {doc["metadata"]["name"]: doc for doc in parsed["deploy/k8s/base/secret.example.yaml"]}
    assert {
        "eidos-factory-db-secrets",
        "eidos-factory-storage-secrets",
        "eidos-factory-api-secrets",
        "eidos-factory-embed-secrets",
        "eidos-factory-indexer-secrets",
        "eidos-factory-github-app-secrets",
        "eidos-factory-console-secrets",
    } <= set(secrets_by_name)
    assert "DATABASE_URL" not in secrets_by_name["eidos-factory-embed-secrets"]["stringData"]
    assert "DATABASE_URL" not in secrets_by_name["eidos-factory-console-secrets"]["stringData"]
    # M20: webhook verification secrets reside strictly on eidos-factory-api-secrets, not indexer-secrets.
    assert "GITHUB_WEBHOOK_SECRET" not in secrets_by_name["eidos-factory-indexer-secrets"]["stringData"]
    assert "GITLAB_WEBHOOK_TOKEN" not in secrets_by_name["eidos-factory-indexer-secrets"]["stringData"]
    assert "PORTAL_SIGNING_SECRET" in secrets_by_name["eidos-factory-api-secrets"]["stringData"]
    for other_secret_name in (
        "eidos-factory-db-secrets",
        "eidos-factory-storage-secrets",
        "eidos-factory-embed-secrets",
        "eidos-factory-indexer-secrets",
        "eidos-factory-console-secrets",
    ):
        assert "PORTAL_SIGNING_SECRET" not in secrets_by_name[other_secret_name]["stringData"], other_secret_name

    # 6. Least-privilege NetworkPolicies
    netpol_docs = {doc["metadata"]["name"]: doc for doc in parsed["deploy/k8s/base/networkpolicy.yaml"]}
    assert {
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
    } == set(netpol_docs)

    # Postgres 5432 reachable ONLY from api-index, worker-indexer, migration (blocks svc-embed, model-seed, web-console).
    pg_in = netpol_docs["postgres-ingress"]["spec"]["ingress"][0]
    assert {p["port"] for p in pg_in["ports"]} == {5432}
    pg_from = {peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"] for peer in pg_in["from"]}
    assert pg_from == {"api-index", "worker-indexer", "migration"}

    # svc-embed 8082 reachable ONLY from api-index, worker-indexer, and monitoring scrapers; egress strictly air-gapped (DNS + RustFS 9000 only).
    embed_in_rules = netpol_docs["svc-embed-ingress"]["spec"]["ingress"]
    assert {p["port"] for rule in embed_in_rules for p in rule["ports"]} == {8082}
    embed_from_components = {
        peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
        for rule in embed_in_rules
        for peer in rule.get("from", [])
        if "podSelector" in peer
    }
    assert embed_from_components == {"api-index", "worker-indexer"}
    embed_from_namespaces = {
        peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
        for rule in embed_in_rules
        for peer in rule.get("from", [])
        if "namespaceSelector" in peer
    }
    assert embed_from_namespaces == {"monitoring"}

    # worker-indexer 8083 restricted to monitoring namespace and same-namespace pods (no unrestricted {} peer).
    wi_in_rules = netpol_docs["worker-indexer-ingress"]["spec"]["ingress"]
    assert {p["port"] for rule in wi_in_rules for p in rule["ports"]} == {8083}
    wi_peers = [peer for rule in wi_in_rules for peer in rule.get("from", [])]
    assert wi_peers and all(peer != {} for peer in wi_peers)
    assert {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}}} in wi_peers
    assert {"podSelector": {}} in wi_peers

    embed_out_ports = {p["port"] for rule in netpol_docs["svc-embed-egress"]["spec"]["egress"] for p in rule["ports"]}
    assert 5432 not in embed_out_ports
    assert 443 not in embed_out_ports
    assert embed_out_ports == {53, 5353, 9000}

    # model-seed Job: ingress blocked, egress allows DNS + RustFS 9000 + public HTTPS 443 (blocks Postgres 5432 & private CIDRs).
    seed_np = netpol_docs["model-seed-egress"]["spec"]
    assert seed_np["ingress"] == []
    seed_out_ports = {p["port"] for rule in seed_np["egress"] for p in rule["ports"]}
    assert 5432 not in seed_out_ports
    assert seed_out_ports == {53, 5353, 9000, 443}
    seed_ip_except = seed_np["egress"][-1]["to"][0]["ipBlock"]["except"]
    for cidr in ("10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16"):
        assert cidr in seed_ip_except

    # web-console egress reaches ONLY DNS and api-index:8081.
    web_out = netpol_docs["web-console-egress"]["spec"]["egress"]
    assert {p["port"] for rule in web_out for p in rule["ports"]} == {53, 5353, 8081}
    assert web_out[1]["to"] == [{"podSelector": {"matchLabels": {"app.kubernetes.io/component": "api-index"}}}]

    # rustfs 9000 reachable from api-index, worker-indexer, svc-embed, model-seed, and migration.
    rustfs_in = netpol_docs["rustfs-ingress"]["spec"]["ingress"][0]
    assert {p["port"] for p in rustfs_in["ports"]} == {9000}
    rustfs_from = {peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"] for peer in rustfs_in["from"]}
    assert {"api-index", "worker-indexer", "svc-embed", "model-seed", "migration"} == rustfs_from

    # Every egress policy allows CoreDNS (53 + 5353).
    for egress_name in (
        "api-index-egress",
        "svc-embed-egress",
        "model-seed-egress",
        "worker-indexer-egress",
        "web-console-egress",
        "migration-egress",
    ):
        dns_rule = netpol_docs[egress_name]["spec"]["egress"][0]
        assert {53, 5353} <= {p["port"] for p in dns_rule["ports"]}, egress_name
        assert any(
            peer["podSelector"]["matchLabels"].get("app.kubernetes.io/name") == "coredns" for peer in dns_rule["to"]
        ), egress_name

    # 7. External S3 overlay deletes bundled rustfs, uses explicit target+namespace on every patch, disables S3_AUTO_CREATE_BUCKET,
    #    replaces object-storage:9000 with HTTPS 443 on api-index/svc-embed/migration, and removes dangling object-storage:9000 on model-seed/worker-indexer.
    ext_kustom = parsed["deploy/k8s/overlays/external-s3/kustomization.yaml"][0]
    assert ext_kustom["resources"] == ["../../base"]
    base_objects: set[tuple[str, str, str]] = set()
    for rel_res in base_kustom["resources"]:
        for doc in _load_yaml_docs(f"deploy/k8s/base/{rel_res}"):
            base_objects.add((doc["apiVersion"], doc["kind"], doc["metadata"]["name"]))

    deleted_objects: set[tuple[str, str, str]] = set()
    patched_netpols: set[str] = set()
    removed_netpols: set[str] = set()
    for entry in ext_kustom["patches"]:
        assert "target" in entry and entry["target"].get("namespace") == "eidos-factory", entry
        if "patch" in entry:
            raw_patch = fast_yaml.safe_load(entry["patch"])
            if isinstance(raw_patch, dict):
                patch_doc = cast(dict[str, Any], raw_patch)
                if patch_doc.get("$patch") == "delete":
                    target = (str(patch_doc["apiVersion"]), str(patch_doc["kind"]), str(patch_doc["metadata"]["name"]))
                    assert target in base_objects, f"Overlay delete targets missing base object: {target}"
                    deleted_objects.add(target)
            elif isinstance(raw_patch, list) and entry["target"].get("kind") == "NetworkPolicy":
                ops = cast(list[dict[str, Any]], raw_patch)
                assert [op["op"] for op in ops] == ["test", "remove"], entry
                assert ops[0]["value"] == "object-storage"
                assert ops[1]["path"] == "/spec/egress/1"
                removed_netpols.add(entry["target"]["name"])
                patched_netpols.add(entry["target"]["name"])
        elif entry["target"].get("kind") == "NetworkPolicy":
            patched_netpols.add(entry["target"]["name"])
    assert {
        ("v1", "Service", "rustfs"),
        ("apps/v1", "StatefulSet", "rustfs"),
        ("networking.k8s.io/v1", "NetworkPolicy", "rustfs-ingress"),
    } == deleted_objects
    assert removed_netpols == {"model-seed-egress", "worker-indexer-egress"}
    assert patched_netpols == {
        "api-index-egress",
        "svc-embed-egress",
        "migration-egress",
        "model-seed-egress",
        "worker-indexer-egress",
    }

    ext_cm = parsed["deploy/k8s/overlays/external-s3/patch-configmap-external-s3.yaml"][0]
    assert ext_cm["data"]["S3_ENDPOINT_URL"].startswith("https://")
    assert ext_cm["data"]["S3_FORCE_PATH_STYLE"] == "false"
    assert ext_cm["data"]["S3_AUTO_CREATE_BUCKET"] == "false"
    assert "S3_PUBLIC_ENDPOINT_URL" not in ext_cm["data"]

    raw_ext_np_patch = fast_yaml.safe_load(
        (REPO_ROOT / "deploy/k8s/overlays/external-s3/patch-networkpolicy-external-s3.yaml").read_text(encoding="utf-8")
    )
    assert isinstance(raw_ext_np_patch, list) and len(raw_ext_np_patch) == 2
    ext_np_test = cast(dict[str, Any], raw_ext_np_patch[0])
    ext_np_replace = cast(dict[str, Any], raw_ext_np_patch[1])
    assert ext_np_test["op"] == "test" and ext_np_test["value"] == "object-storage"
    assert ext_np_replace["op"] == "replace" and ext_np_replace["path"] == "/spec/egress/1"
    ext_np_val = cast(dict[str, Any], ext_np_replace["value"])
    assert ext_np_val["ports"] == [{"protocol": "TCP", "port": 443}]
    assert "169.254.0.0/16" in ext_np_val["to"][0]["ipBlock"]["except"]

    # 8. .agents/environment.json is POSIX /bin/sh-safe (no pipefail), pins uv 0.13.13, eidos-ai==1.4.0, and SHA-256 k8s tools.
    env_json = orjson.loads((REPO_ROOT / ".agents/environment.json").read_bytes())
    install_cmd = env_json["install"]
    assert "set -eu;" in install_cmd
    assert "pipefail" not in install_cmd
    assert "uv/0.13.13/install.sh" in install_cmd
    assert "eidos-ai==1.4.0" in install_cmd
    assert "helm-v4.3.3-linux-${arch}.tar.gz" in install_cmd
    assert "release/v1.38.0/bin/linux/${arch}/kubectl" in install_cmd
    assert "download/v0.8.0/kubeconform-linux-${arch}.tar.gz" in install_cmd
    assert "sha256sum -c -" in install_cmd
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
    """Validate .devcontainer JSONC, 1:1 SHA-256 feature lock parity, and executable post-create.sh."""
    dc_dir = REPO_ROOT / ".devcontainer"
    dc_json_raw = (dc_dir / "devcontainer.json").read_text(encoding="utf-8")
    dc_cfg = orjson.loads(_strip_jsonc_line_comments(dc_json_raw))
    lock_cfg = orjson.loads((dc_dir / "devcontainer-lock.json").read_bytes())

    assert dc_cfg["image"] == "ubuntu:26.04"
    assert dc_cfg["remoteUser"] == "ubuntu"
    assert dc_cfg["updateRemoteUserUID"] is True
    assert dc_cfg["containerEnv"]["UV_LINK_MODE"] == "copy"
    assert dc_cfg["initializeCommand"] == 'mkdir -p "${localEnv:HOME}/.gemini"'
    assert "onCreateCommand" not in dc_cfg
    assert dc_cfg["postCreateCommand"] == "bash .devcontainer/post-create.sh"
    assert set(dc_cfg["forwardPorts"]) == {3000, 5173, 8000, 8081, 8082, 8083, 9000, 9001, 5432}
    assert set(dc_cfg["portsAttributes"]) == {str(p) for p in dc_cfg["forwardPorts"]}
    assert "source=${localEnv:HOME}/.gemini,target=/home/ubuntu/.gemini,type=bind" in dc_cfg["mounts"]
    assert dc_cfg["features"]["ghcr.io/devcontainers/features/node:latest"] == {
        "version": "22",
        "pnpmVersion": "12.21.0",
    }
    assert dc_cfg["features"]["ghcr.io/devcontainers/features/kubectl-helm-minikube:latest"] == {
        "version": "1.38.0",
        "helm": "4.3.3",
        "minikube": "none",
    }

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
    assert 'KUBECONFORM_VERSION="v0.8.0"' in post_text
    assert "sha256sum -c -" in post_text
    env_install = orjson.loads((REPO_ROOT / ".agents/environment.json").read_bytes())["install"]
    for kc_sha in (
        "9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883",
        "1f53fc8e81258197a35e8603054162a5af1de8c5af13746c71ab680d9534ed87",
    ):
        assert kc_sha in post_text
        assert kc_sha in env_install
    assert "kubectl version --client" in post_text
    assert "helm version --short" in post_text
    assert "kubeconform -v" in post_text
    assert "(cd apps/web-console && pnpm install --frozen-lockfile)" in post_text
    assert 'COMPANION_EIDOS_DIR=".companion_repos/eidos"' in post_text
    assert 'COMPANION_EIDOS_URL="https://github.com/mchawa/eidos.git"' in post_text
    bash_check = subprocess.run(["bash", "-n", str(post_create)], capture_output=True, text=True, check=False)
    assert bash_check.returncode == 0, bash_check.stderr


def test_ci_compose_smoke_and_ghcr_release_workflows_valid() -> None:
    """Validate all GitHub Actions workflows for SHA pinning, zizmor hardening, Compose smoke, and 4-image GHCR parity."""
    wf_paths = sorted((REPO_ROOT / ".github/workflows").glob("*.yml"))
    assert {p.name for p in wf_paths} == {"ci.yml", "docs.yml", "eidos-drift.yml", "release.yml"}

    workflows: dict[str, dict[str, Any]] = {}
    for wf_path in wf_paths:
        raw_wf = fast_yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        assert isinstance(raw_wf, dict), wf_path.name
        wf = cast(dict[str, Any], raw_wf)
        workflows[wf_path.name] = wf

        assert wf["permissions"] == {"contents": "read"}, wf_path.name
        for job_name, job in wf["jobs"].items():
            assert isinstance(job.get("timeout-minutes"), int) and job["timeout-minutes"] > 0, (wf_path.name, job_name)
            for step in job["steps"]:
                uses = step.get("uses")
                if uses is not None:
                    assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", uses), (
                        f"Unpinned action in {wf_path.name}:{job_name}: {uses}"
                    )
                    if uses.startswith("actions/checkout@"):
                        assert step.get("with", {}).get("persist-credentials") is False, (wf_path.name, job_name)
                run_script = step.get("run")
                if run_script is not None:
                    assert "${{" not in run_script, f"Raw template interpolation in {wf_path.name}:{job_name}"
                    bash_check = subprocess.run(
                        ["bash", "-n"], input=run_script, capture_output=True, text=True, check=False
                    )
                    assert bash_check.returncode == 0, (wf_path.name, job_name, bash_check.stderr)

    # CI checks prek pinning, docs ruff, k8s-manifests (kustomize + helm + kubeconform), web-console, postgres-integration, and compose-smoke (incl. worker-indexer zero-ML).
    ci_wf = workflows["ci.yml"]
    prek_step = next(s for s in ci_wf["jobs"]["prek"]["steps"] if s.get("uses", "").startswith("j178/prek-action@"))
    prek_ver = str(prek_step.get("with", {}).get("prek-version", ""))
    assert re.fullmatch(r"\d+\.\d+\.\d+", prek_ver), f"prek-version must be pinned semver, got {prek_ver!r}"
    test_script = "\n".join(step["run"] for step in ci_wf["jobs"]["test"]["steps"] if "run" in step)
    assert "uv run ruff check packages apps tests docs" in test_script
    assert "uv run ruff format --check packages apps tests docs" in test_script
    k8s_job = ci_wf["jobs"]["k8s-manifests"]
    k8s_script = "\n".join(step["run"] for step in k8s_job["steps"] if "run" in step)
    assert "kubectl kustomize deploy/k8s/base" in k8s_script
    assert "kubectl kustomize deploy/k8s/overlays/external-s3" in k8s_script
    assert "helm lint --strict deploy/helm/eidos-factory" in k8s_script
    assert "kubeconform -strict" in k8s_script
    assert "sha256sum -c -" in k8s_script
    assert ci_wf["jobs"]["web-console"]["defaults"]["run"]["working-directory"] == "apps/web-console"
    pg_int_script = "\n".join(step["run"] for step in ci_wf["jobs"]["postgres-integration"]["steps"] if "run" in step)
    assert "python -m api_index.db.migrate" in pg_int_script
    assert "python -m worker_indexer.db.migrate" in pg_int_script

    smoke_job = ci_wf["jobs"]["compose-smoke"]
    smoke_steps = smoke_job["steps"]
    combined_smoke = "\n".join(step["run"] for step in smoke_steps if "run" in step)
    assert "-f deploy/compose/docker-compose.infra.yml" in combined_smoke
    assert "-f deploy/compose/docker-compose.apps.yml" in combined_smoke
    assert "docker-compose.apps.yml up -d --build" in combined_smoke
    assert "migrate-api-index" in combined_smoke
    assert "migrate-worker-indexer" in combined_smoke
    assert "RUSTFS_ACCESS_KEY=" in combined_smoke
    assert "http://127.0.0.1:8081/readyz" in combined_smoke
    assert "http://127.0.0.1:8082/readyz" in combined_smoke
    assert "http://127.0.0.1:8083/readyz" in combined_smoke
    assert "http://127.0.0.1:3000/healthz" in combined_smoke
    assert "unexpected eidos binary in svc-embed" in combined_smoke
    assert "import onnxruntime, tokenizers, numpy" in combined_smoke
    assert "unexpected ML packages in worker-indexer" in combined_smoke
    assert "/opt/eidos/uv-tools/eidos-ai/bin/python" in combined_smoke
    svc_embed_smoke_block = combined_smoke.split("exec -T svc-embed", maxsplit=1)[1].split(
        "exec -T worker-indexer", maxsplit=1
    )[0]
    assert "eidos --version" not in svc_embed_smoke_block
    assert any("logs --no-color" in step.get("run", "") for step in smoke_steps if step.get("if") == "failure()")
    assert any(
        "docker-compose.apps.yml down -v --remove-orphans" in step.get("run", "")
        for step in smoke_steps
        if step.get("if") == "always()"
    )

    # eidos-drift pins eidos-ai==1.4.0 and runs --strict --fail-on-warnings.
    drift_script = "\n".join(
        step["run"] for step in workflows["eidos-drift.yml"]["jobs"]["eidos-drift"]["steps"] if "run" in step
    )
    assert "eidos-ai==1.4.0" in drift_script
    assert "--strict --fail-on-warnings" in drift_script

    # release.yml triggers on semver tags + workflow_dispatch dry-run default and builds exact 4 K8s images.
    release_wf = workflows["release.yml"]
    assert release_wf["concurrency"]["cancel-in-progress"] is False
    release_on = release_wf.get("on", release_wf.get(True))
    assert isinstance(release_on, dict)
    assert "tags" in release_on["push"]
    dispatch_input = release_on["workflow_dispatch"]["inputs"]["push_images"]
    assert dispatch_input["type"] == "boolean" and dispatch_input["default"] is False

    pub_job = release_wf["jobs"]["publish-images"]
    assert set(pub_job.get("needs", [])) == {"validate-python", "validate-web-console"}
    assert pub_job["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
    }
    matrix_map = {entry["name"]: entry["dockerfile"] for entry in pub_job["strategy"]["matrix"]["include"]}
    expected_images = {
        "api-index": "apps/api-index/Dockerfile",
        "svc-embed": "apps/svc-embed/Dockerfile",
        "worker-indexer": "apps/worker-indexer/Dockerfile",
        "web-console": "apps/web-console/Dockerfile",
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

    qemu_step = next(s for s in pub_job["steps"] if s.get("uses", "").startswith("docker/setup-qemu-action@"))
    assert qemu_step["with"]["cache-image"] is False
    buildx_step = next(s for s in pub_job["steps"] if s.get("uses", "").startswith("docker/setup-buildx-action@"))
    assert buildx_step["with"]["cache-binary"] is False

    build_step = next(s for s in pub_job["steps"] if s.get("id") == "build")
    assert build_step["with"]["platforms"] == "linux/amd64,linux/arm64"
    assert build_step["with"]["sbom"] is True
    assert build_step["with"]["provenance"] is False
    assert "cache-from" not in build_step["with"] and "cache-to" not in build_step["with"]

    attest_step = next(s for s in pub_job["steps"] if s.get("uses", "").startswith("actions/attest-build-provenance@"))
    assert attest_step["with"]["push-to-registry"] is True

    # .github/dependabot.yml covers uv, npm, github-actions, docker, and docker-compose with cooldown.
    dep_path = REPO_ROOT / ".github/dependabot.yml"
    assert dep_path.is_file()
    dep_cfg = cast(dict[str, Any], fast_yaml.safe_load(dep_path.read_text(encoding="utf-8")))
    assert dep_cfg["version"] == 2
    ecosystems = {entry["package-ecosystem"] for entry in dep_cfg["updates"]}
    assert {"uv", "npm", "github-actions", "docker", "docker-compose"} <= ecosystems
    assert all(entry.get("cooldown", {}).get("default-days", 0) >= 7 for entry in dep_cfg["updates"])


def test_service_docs_sync_script_and_zensical_config_valid() -> None:
    """Validate docs/zensical.toml and docs/sync_service_docs.py cover the 5 active workspace members."""
    zensical_cfg = tomllib.loads((REPO_ROOT / "docs/zensical.toml").read_text(encoding="utf-8"))
    nav = zensical_cfg["project"]["nav"]
    services_section = next(item["Services & Packages"] for item in nav if "Services & Packages" in item)
    nav_slugs = {next(iter(entry.keys())) for entry in services_section}
    expected_slugs = {"factory-core", "api-index", "svc-embed", "worker-indexer", "web-console"}
    assert nav_slugs == expected_slugs

    sync_src = (REPO_ROOT / "docs/sync_service_docs.py").read_text(encoding="utf-8")
    for slug in expected_slugs:
        assert f'"{slug}"' in sync_src, slug


def test_python_workspace_stack_dependencies_policy() -> None:
    """Verify Python apps declare FastAPI (not raw Starlette) and factory-core isolates DB deps in [db] without PyYAML/typer/rich."""

    def _normalize_list(deps: list[str]) -> set[str]:
        names: set[str] = set()
        for dep in deps:
            base = dep.split(";")[0].split("@")[0].split("[")[0]
            for op in ("==", ">=", "<=", "~=", "!=", ">", "<"):
                base = base.split(op)[0]
            names.add(re.sub(r"[-_.]+", "-", base.strip().lower()))
        return names

    core_project = tomllib.loads((REPO_ROOT / "packages/factory-core/pyproject.toml").read_text(encoding="utf-8")).get(
        "project", {}
    )
    core_base_deps = _normalize_list(list(core_project.get("dependencies", [])))
    core_db_deps = _normalize_list(list(core_project.get("optional-dependencies", {}).get("db", [])))
    assert {"pydantic", "orjson", "fastyaml-rs", "httpx"} <= core_base_deps
    assert {"alembic", "sqlalchemy", "sqlmodel", "psycopg"} <= core_db_deps
    assert not (core_base_deps & {"alembic", "sqlalchemy", "sqlmodel", "psycopg", "pyyaml", "typer", "rich"})

    for app_rel in (
        "apps/api-index/pyproject.toml",
        "apps/svc-embed/pyproject.toml",
        "apps/worker-indexer/pyproject.toml",
    ):
        app_project = tomllib.loads((REPO_ROOT / app_rel).read_text(encoding="utf-8")).get("project", {})
        app_deps = _normalize_list(list(app_project.get("dependencies", [])))
        assert "fastapi" in app_deps, app_rel
        assert "starlette" not in app_deps, app_rel
        assert not (app_deps & {"pyyaml", "typer", "rich"}), app_rel
