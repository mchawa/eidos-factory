"""Tests for /healthz, /readyz, /metrics, OpenAPI 3.1 bidirectional parity, runtime bootstrap, and CLI entrypoint."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fast_yaml
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

import api_index.api.app as api_app_mod
from api_index import (
    ApiIndexSettings,
    EmbedProxyClient,
    build_api_index_app,
    build_api_index_runtime_from_env,
    load_api_index_settings_from_env,
    serve_api_index,
)
from factory_core.observability import CONTENT_TYPE_PROMETHEUS
from factory_core.storage import FilesystemSnapshotStore

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_tests_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


def _openapi_path() -> Path:
    return Path(__file__).resolve().parents[1] / "openapi.yaml"


def test_openapi_bidirectional_route_parity(tmp_path: Path) -> None:
    """Every FastAPI route in api-index must match openapi.yaml paths and HTTP methods 1-to-1."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    app = build_api_index_app(store=store, snapshot_store=fs_store)
    assert isinstance(app, FastAPI)

    generated_paths = app.openapi().get("paths", {})
    assert isinstance(generated_paths, dict)
    app_ops: set[tuple[str, str]] = set()
    for path, methods_map in generated_paths.items():
        assert isinstance(path, str)
        assert isinstance(methods_map, dict)
        for method in methods_map:
            if isinstance(method, str) and method.lower() in ("get", "post", "put", "patch", "delete"):
                app_ops.add((method.upper(), path))

    assert _openapi_path().is_file()
    assert not (Path(__file__).resolve().parents[1] / "src" / "api_index" / "api" / "openapi.yaml").exists()
    raw_doc = fast_yaml.safe_load(_openapi_path().read_text(encoding="utf-8"))
    assert isinstance(raw_doc, dict)
    assert raw_doc.get("openapi") == "3.1.0"
    paths = raw_doc.get("paths")
    assert isinstance(paths, dict)

    spec_ops: set[tuple[str, str]] = set()
    for path, methods_map in paths.items():
        assert isinstance(path, str)
        assert isinstance(methods_map, dict)
        for method in methods_map:
            if isinstance(method, str) and method.lower() in ("get", "post", "put", "patch", "delete"):
                spec_ops.add((method.upper(), path))

    assert len(app_ops) == 38
    assert app_ops == spec_ops


def test_healthz_readyz_metrics_and_no_remote_query_routes(tmp_path: Path) -> None:
    """Verify /healthz (zero DB dep), /readyz (DB+Storage required, embed optional), /metrics, and 404 on retired paths."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    fs_store.root_dir.mkdir(parents=True, exist_ok=True)

    # Embed service degraded/unreachable must NOT fail /readyz!
    def _fail_embed(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "warming up"})

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_fail_embed))
    degraded_embed = EmbedProxyClient(
        base_url="http://svc-embed:8082",
        internal_token="tok",
        http_client=mock_http,
    )
    app = build_api_index_app(store=store, snapshot_store=fs_store, embed_proxy=degraded_embed)

    with TestClient(app) as client:
        # /healthz always 200 even if DB is down
        store.set_healthy(False)
        hz = client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json()["status"] == "ok"
        assert hz.json()["service"] == "eidos-factory-api-index"

        # /readyz returns 503 when DB is unhealthy
        rz_down = client.get("/readyz")
        assert rz_down.status_code == 503
        assert rz_down.json()["db_ok"] is False

        # /readyz returns 200 when DB + storage healthy even when optional svc-embed is 503!
        store.set_healthy(True)
        rz_ok = client.get("/readyz")
        assert rz_ok.status_code == 200
        assert rz_ok.json()["status"] == "ready"
        assert rz_ok.json()["db_ok"] is True
        assert rz_ok.json()["storage_ok"] is True
        assert rz_ok.json()["embed_ok"] is False

        # Retired remote query endpoints do NOT exist (404)
        assert client.post("/v1/context", json={}).status_code == 404
        assert client.post("/v1/blast-radius", json={}).status_code == 404

        # /metrics emits Prometheus text exposition with bounded route labels
        metrics_resp = client.get("/metrics")
        assert metrics_resp.status_code == 200
        assert metrics_resp.headers["content-type"] == CONTENT_TYPE_PROMETHEUS
        assert "eidos_api_http_requests_total" in metrics_resp.text
        assert 'route="/readyz"' in metrics_resp.text

    asyncio.run(mock_http.aclose())


def test_runtime_from_env_and_serve_entrypoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify build_api_index_runtime_from_env validation, creation, and serve_api_index wiring."""
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        build_api_index_runtime_from_env({})

    runtime = build_api_index_runtime_from_env(
        {
            "DATABASE_URL": "postgresql://factory:factory@127.0.0.1:5432/eidos_factory",
            "STORAGE_BACKEND": "filesystem",
            "SNAPSHOT_LOCAL_DIR": str(tmp_path / "snaps"),
            "ALLOWED_SECRET_ENVS": "GITHUB_TOKEN,GITHUB_WEBHOOK_SECRET",
            "EMBED_SERVICE_URL": "http://127.0.0.1:8082",
            "EMBED_INTERNAL_TOKEN": "internal-test-token",
        }
    )
    assert runtime.allowed_secret_envs == frozenset({"GITHUB_TOKEN", "GITHUB_WEBHOOK_SECRET"})
    assert runtime.embed_proxy.is_configured is True
    asyncio.run(runtime.aclose())

    called: dict[str, Any] = {}
    monkeypatch.setattr(api_app_mod, "build_api_index_runtime_from_env", lambda: runtime)
    monkeypatch.setattr(
        api_app_mod.uvicorn,
        "run",
        lambda app, *, host, port, log_config: called.update(
            {"app": app, "host": host, "port": port, "log_config": log_config}
        ),
    )
    serve_api_index(host="0.0.0.0", port=8081)
    assert called["host"] == "0.0.0.0"
    assert called["port"] == 8081
    assert called["log_config"] is None

    # build_api_index_app requires store + snapshot_store when runtime is omitted
    with pytest.raises(ValueError, match="requires either"):
        build_api_index_app()

    # __main__.py parses --host/--port via stdlib argparse and delegates to serve_api_index
    import api_index.__main__ as main_mod

    served_args: list[tuple[str, int]] = []
    monkeypatch.setattr(main_mod, "serve_api_index", lambda *, host, port: served_args.append((host, port)))
    assert main_mod.main(["--host", "0.0.0.0", "--port", "9081"]) == 0
    assert served_args == [("0.0.0.0", 9081)]

    # Settings loader & apps/api-index/config/.env.example verification
    settings = load_api_index_settings_from_env(
        {
            "DATABASE_URL": "postgresql://factory:factory@127.0.0.1:5432/eidos_factory",
            "ADMIN_API_TOKEN": "bootstrap-tok",
            "EMBED_SERVICE_URL": "http://127.0.0.1:8082",
            "EMBED_INTERNAL_TOKEN": "embed-tok",
            "EMBED_PROXY_TIMEOUT_SECONDS": "40",
            "API_INDEX_ALLOW_PRIVATE_CLONE_HOSTS": "true",
            "API_INDEX_READYZ_PROBE_TIMEOUT_SECONDS": "1.5",
            "API_INDEX_READYZ_EMBED_TIMEOUT_SECONDS": "0.5",
            "LOG_LEVEL": "debug",
        }
    )
    assert settings.admin_api_token == "bootstrap-tok"
    assert settings.embed_proxy_timeout_seconds == 40.0
    assert settings.allow_private_clone_hosts is True
    assert settings.readyz_probe_timeout_seconds == 1.5
    assert settings.readyz_embed_timeout_seconds == 0.5
    assert settings.log_level == "DEBUG"

    # Non-finite floats fall back safely in env parser and are rejected by Pydantic v2 ApiIndexSettings
    safe_settings = load_api_index_settings_from_env(
        {
            "DATABASE_URL": "postgresql://factory:factory@127.0.0.1:5432/eidos_factory",
            "EMBED_PROXY_TIMEOUT_SECONDS": "nan",
            "API_INDEX_READYZ_PROBE_TIMEOUT_SECONDS": "inf",
        }
    )
    assert safe_settings.embed_proxy_timeout_seconds == 35.0
    assert safe_settings.readyz_probe_timeout_seconds == 2.0
    with pytest.raises(ValidationError):
        ApiIndexSettings(database_url="   ")
    with pytest.raises(ValidationError):
        ApiIndexSettings(database_url="postgresql://x", embed_proxy_timeout_seconds=float("inf"))

    env_example = Path(__file__).resolve().parents[1] / "config" / ".env.example"
    assert env_example.is_file()
    env_text = env_example.read_text(encoding="utf-8")
    for expected_key in (
        "DATABASE_URL=",
        "STORAGE_BACKEND=",
        "S3_ENDPOINT_URL=",
        "ADMIN_API_TOKEN=",
        "EMBED_SERVICE_URL=",
        "EMBED_INTERNAL_TOKEN=",
        "EMBED_PROXY_TIMEOUT_SECONDS=35",
        "GITHUB_WEBHOOK_SECRET=",
        "GITLAB_WEBHOOK_TOKEN=",
    ):
        assert expected_key in env_text


def test_readyz_concurrent_bounded_timeouts_survive_stalled_embed(tmp_path: Path) -> None:
    """/readyz bounds optional svc-embed & storage checks concurrently so stalled svc-embed never fails readiness."""
    import time

    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    fs_store.root_dir.mkdir(parents=True, exist_ok=True)

    class _StalledEmbedProxy(EmbedProxyClient):
        async def check_health(self, *, embeddings_enabled_setting: bool = True, timeout_seconds: float | None = None):
            await asyncio.sleep(5.0)
            return await super().check_health(
                embeddings_enabled_setting=embeddings_enabled_setting,
                timeout_seconds=timeout_seconds,
            )

    stalled_embed = _StalledEmbedProxy(base_url="http://svc-embed:8082", internal_token="tok")
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        embed_proxy=stalled_embed,
        readyz_probe_timeout_seconds=0.25,
        readyz_embed_timeout_seconds=0.1,
    )
    with TestClient(app) as client:
        start = time.monotonic()
        resp = client.get("/readyz")
        elapsed = time.monotonic() - start
        assert resp.status_code == 200
        assert elapsed < 0.6
        data = resp.json()
        assert data["status"] == "ready"
        assert data["db_ok"] is True
        assert data["storage_ok"] is True
        assert data["embed_ok"] is False

    class _StalledStorage(FilesystemSnapshotStore):
        async def check_health(self) -> bool:
            await asyncio.sleep(5.0)
            return True

    app_stalled_storage = build_api_index_app(
        store=store,
        snapshot_store=_StalledStorage(tmp_path / "snaps"),
        embed_proxy=stalled_embed,
        readyz_probe_timeout_seconds=0.12,
        readyz_embed_timeout_seconds=0.1,
    )
    with TestClient(app_stalled_storage) as client:
        start = time.monotonic()
        resp = client.get("/readyz")
        elapsed = time.monotonic() - start
        assert resp.status_code == 503
        assert elapsed < 0.6
        assert resp.json()["db_ok"] is True
        assert resp.json()["storage_ok"] is False
        assert resp.json()["embed_ok"] is False
