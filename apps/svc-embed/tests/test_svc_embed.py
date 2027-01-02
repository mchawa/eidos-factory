"""Tests for svc-embed HTTP API, warm K-worker pool, model sync, and CTR-SVC-EMBED invariants."""

from __future__ import annotations

import ast
import asyncio
import base64
import os
import runpy
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import fast_yaml
import httpx
import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from factory_core.observability import CONTENT_TYPE_PROMETHEUS
from factory_core.storage import FilesystemSnapshotStore, StorageError
from svc_embed import (
    DEFAULT_MAX_EMBED_BODY_BYTES,
    SERVICE_NAME,
    EmbeddingPoolError,
    EmbeddingPoolOverloadedError,
    EmbeddingWorkerPool,
    EmbedRequest,
    EmbedResponse,
    HealthResponse,
    ReadyResponse,
    SvcEmbedSettings,
    build_svc_embed_app,
    create_pool_from_env,
    load_svc_embed_settings,
    serve_svc_embed,
    sync_model_cache_from_store,
)
from svc_embed.api.app import _format_validation_error
from svc_embed.services.pool import _minimal_embed_env

SVC_EMBED_APP_ROOT = Path(__file__).resolve().parents[1]
SVC_EMBED_SRC = SVC_EMBED_APP_ROOT / "src" / "svc_embed"


def _write_fake_embed_worker(
    script_path: Path,
    *,
    crash_once_marker: Path | None = None,
    always_crash_on_embed: bool = False,
    fail_ready: bool = False,
    delay_seconds: float = 0.0,
    startup_delay_seconds: float = 0.0,
    noisy_stderr_bytes: int = 0,
    echo_env_keys: bool = False,
) -> list[str]:
    marker_repr = repr(str(crash_once_marker)) if crash_once_marker is not None else "None"
    code = f"""import base64, os, pathlib, struct, sys, time, orjson
fail_ready = {fail_ready!r}
marker = {marker_repr}
always_crash = {always_crash_on_embed!r}
delay = {delay_seconds!r}
startup_delay = {startup_delay_seconds!r}
noisy_stderr_bytes = {noisy_stderr_bytes!r}
echo_env_keys = {echo_env_keys!r}

if startup_delay > 0:
    time.sleep(startup_delay)

if noisy_stderr_bytes > 0:
    chunk = (b"stderr-noise-line\\n" * 64)
    written = 0
    while written < noisy_stderr_bytes:
        sys.stderr.buffer.write(chunk)
        sys.stderr.buffer.flush()
        written += len(chunk)

if fail_ready:
    sys.stdout.write(orjson.dumps({{"ready": False, "error": "Harrier ONNX weights missing"}}).decode() + "\\n")
    sys.stdout.flush()
    raise SystemExit(1)

pid = os.getpid()
sys.stdout.write(orjson.dumps({{
    "ready": True,
    "model_id": "microsoft/harrier-oss-v1-270m",
    "embedding_dim": 1024,
}}).decode() + "\\n")
sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = orjson.loads(line)
    op = req.get("op", "embed")
    if op == "shutdown":
        sys.stdout.write(orjson.dumps({{"id": req.get("id"), "ok": True}}).decode() + "\\n")
        sys.stdout.flush()
        break
    if always_crash:
        raise SystemExit(2)
    if marker and not pathlib.Path(marker).exists():
        pathlib.Path(marker).write_text(str(pid), encoding="utf-8")
        raise SystemExit(1)
    if delay > 0:
        time.sleep(delay)
    texts = req.get("texts") or []
    is_query = bool(req.get("is_query", False))
    tag = 1.0 if is_query else 0.5
    embs = []
    for t in texts:
        vec = [tag, float(len(t)), float(pid)] + [0.0] * 1021
        blob = struct.pack("<1024f", *vec)
        embs.append(base64.b64encode(blob).decode("ascii"))
    model_id = "microsoft/harrier-oss-v1-270m"
    if echo_env_keys:
        model_id = "env:" + ",".join(sorted(os.environ.keys()))
    sys.stdout.write(orjson.dumps({{
        "id": req.get("id"),
        "model_id": model_id,
        "embedding_dim": 1024,
        "embeddings_b64": embs,
    }}).decode() + "\\n")
    sys.stdout.flush()
"""
    script_path.write_text(code, encoding="utf-8")
    return [sys.executable, str(script_path)]


def _write_custom_worker(script_path: Path, body: str) -> list[str]:
    script_path.write_text(body, encoding="utf-8")
    return [sys.executable, str(script_path)]


@pytest.mark.invariant
def test_svc_embed_internal_auth_bounds_and_503_degradation(tmp_path: Path) -> None:
    """Verify INV-EMBED-SVC-DB-FREE-AND-AUTH: DB-free posture, EMBED_INTERNAL_TOKEN fail-closed auth, bounds, and 503."""
    # 1. Static DB-free & stack-policy invariant check across all svc_embed source files.
    forbidden_modules = (
        "factory_core.db",
        "factory_core.auth",
        "factory_core.cli",
        "sqlmodel",
        "sqlalchemy",
        "psycopg",
        "alembic",
        "starlette",
        "typer",
        "rich",
        "json",
        "yaml",
    )
    py_files = sorted(SVC_EMBED_SRC.rglob("*.py"))
    assert py_files
    for py_file in py_files:
        src = py_file.read_text(encoding="utf-8")
        assert "DATABASE_URL" not in src, f"svc_embed must never read DATABASE_URL ({py_file})"
        tree = ast.parse(src, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(
                        alias.name == bad or alias.name.startswith(f"{bad}.") for bad in forbidden_modules
                    ), f"Forbidden DB/auth import '{alias.name}' in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(node.module == bad or node.module.startswith(f"{bad}.") for bad in forbidden_modules), (
                    f"Forbidden DB/auth import '{node.module}' in {py_file}"
                )

    # 1b. Canonical config/.env.example exists and remains strictly PostgreSQL-free.
    env_example = SVC_EMBED_APP_ROOT / "config" / ".env.example"
    assert env_example.is_file(), f"Missing {env_example}"
    env_example_text = env_example.read_text(encoding="utf-8")
    assert "DATABASE_URL" not in env_example_text
    assert "EMBED_INTERNAL_TOKEN=" in env_example_text
    assert "EMBED_WORKERS=" in env_example_text
    assert "EMBED_ONNX_INTRA_OP_THREADS=" in env_example_text
    assert "EMBED_MODEL_SYNC_RETRY_SECONDS=" in env_example_text
    assert "EMBED_SEED_STORAGE_WAIT_SECONDS=" in env_example_text

    # 2. Verify OpenAPI 3.1 contract parity with CTR-SVC-EMBED routes.
    openapi_path = SVC_EMBED_APP_ROOT / "openapi.yaml"
    assert not (SVC_EMBED_SRC / "api" / "openapi.yaml").exists()
    raw_spec = fast_yaml.safe_load(openapi_path.read_text(encoding="utf-8"))
    assert isinstance(raw_spec, dict)
    spec = cast(dict[str, Any], raw_spec)
    assert spec["openapi"] == "3.1.0"
    assert spec["info"]["version"] == "1.1.0"
    assert set(spec["paths"].keys()) == {"/healthz", "/readyz", "/metrics", "/v1/embed"}
    assert "get" in spec["paths"]["/healthz"]
    assert "get" in spec["paths"]["/readyz"]
    assert "get" in spec["paths"]["/metrics"]
    assert "post" in spec["paths"]["/v1/embed"]

    async def _run() -> None:
        worker_argv = _write_fake_embed_worker(tmp_path / "worker.py")

        # 3. Fail closed when EMBED_INTERNAL_TOKEN is unset/empty.
        pool_no_token = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=worker_argv)
        app_no_token = build_svc_embed_app(pool=pool_no_token, host_env={}, warm_on_startup=False)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_no_token), base_url="http://test"
            ) as client:
                r_unset = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer any-token"},
                    json={"texts": ["hello"]},
                )
                assert r_unset.status_code == 401
                assert r_unset.headers.get("www-authenticate") == "Bearer"
        finally:
            await pool_no_token.aclose()

        # 4. Authenticated API, /healthz, /readyz, /metrics, input bounds, and 256 KiB cap.
        pool = EmbeddingWorkerPool(
            enabled=True,
            num_workers=2,
            max_queue_depth=4,
            worker_argv=worker_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=10.0,
        )
        token = "internal-embed-secret-value"
        auth_hdr = {"Authorization": f"Bearer {token}"}
        app = build_svc_embed_app(pool=pool, host_env={"EMBED_INTERNAL_TOKEN": token}, warm_on_startup=False)
        assert isinstance(app, FastAPI)
        live_routes = {
            (method.lower(), route.path)
            for route in app.routes
            if isinstance(route, APIRoute)
            for method in (route.methods or ())
        }
        spec_routes = {
            (method.lower(), path)
            for path, methods in spec["paths"].items()
            for method in methods
            if method.lower() in {"get", "post", "put", "patch", "delete"}
        }
        assert (
            live_routes
            == spec_routes
            == {
                ("get", "/healthz"),
                ("get", "/readyz"),
                ("get", "/metrics"),
                ("post", "/v1/embed"),
            }
        )

        # Exercise the registered RequestValidationError -> 400 exception handler directly.
        handler = cast(Any, app.exception_handlers[RequestValidationError])
        val_resp = await handler(
            cast(Any, None),
            RequestValidationError([{"loc": ("body", "texts"), "msg": "Field required"}]),
        )
        assert val_resp.status_code == 400
        assert b"texts: Field required" in val_resp.body

        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # Liveness is always 200 unauthenticated.
                hz = await client.get("/healthz")
                assert hz.status_code == 200
                assert hz.json()["status"] == "ok"
                assert hz.json()["service"] == SERVICE_NAME

                # Before warmup, enabled with 0 ready workers -> /readyz returns 503.
                rz_cold = await client.get("/readyz")
                assert rz_cold.status_code == 503
                cold_body = rz_cold.json()
                assert cold_body["backend"] == "harrier"
                assert cold_body["enabled"] is True
                assert cold_body["ready"] is False
                assert cold_body["workers_ready"] == 0
                assert cold_body["workers_total"] == 2
                assert cold_body["queue_depth"] == 0

                # Warm workers -> /readyz returns 200 with workers_ready == 2.
                warmed = await pool.start()
                assert warmed == 2
                rz_warm = await client.get("/readyz")
                assert rz_warm.status_code == 200
                warm_body = rz_warm.json()
                assert warm_body["backend"] == "harrier"
                assert warm_body["enabled"] is True
                assert warm_body["ready"] is True
                assert warm_body["workers_ready"] == 2
                assert warm_body["workers_total"] == 2
                assert warm_body["model_id"] == "microsoft/harrier-oss-v1-270m"
                assert warm_body["embedding_dim"] == 1024

                # Missing / malformed / wrong Bearer tokens -> 401.
                assert (await client.post("/v1/embed", json={"texts": ["x"]})).status_code == 401
                assert (
                    await client.post(
                        "/v1/embed", headers={"Authorization": "Basic dXNlcjpwYXNz"}, json={"texts": ["x"]}
                    )
                ).status_code == 401
                assert (
                    await client.post(
                        "/v1/embed", headers={"Authorization": "Bearer wrong-token"}, json={"texts": ["x"]}
                    )
                ).status_code == 401
                assert (
                    await client.post("/v1/embed", headers={"Authorization": "Bearer  "}, json={"texts": ["x"]})
                ).status_code == 401
                assert (
                    await client.post("/v1/embed", headers={"Authorization": "Bearer bad\ttok"}, json={"texts": ["x"]})
                ).status_code == 401

                # Valid query and document requests -> 200 with float32 base64 vectors.
                res_q = await client.post(
                    "/v1/embed", headers=auth_hdr, json={"texts": ["auth token check"], "is_query": True}
                )
                assert res_q.status_code == 200
                body_q = res_q.json()
                assert body_q["model_id"] == "microsoft/harrier-oss-v1-270m"
                assert body_q["embedding_dim"] == 1024
                raw_q = base64.b64decode(body_q["embeddings_b64"][0])
                assert len(raw_q) == 1024 * 4
                vals_q = struct.unpack("<1024f", raw_q)
                assert vals_q[0] == pytest.approx(1.0)
                assert vals_q[1] == pytest.approx(float(len("auth token check")))

                res_d = await client.post("/v1/embed", headers=auth_hdr, json={"texts": ["doc one", "doc two"]})
                assert res_d.status_code == 200
                body_d = res_d.json()
                assert len(body_d["embeddings_b64"]) == 2
                vals_d = struct.unpack("<1024f", base64.b64decode(body_d["embeddings_b64"][0]))
                assert vals_d[0] == pytest.approx(0.5)

                # Input validation bounds -> 400.
                assert (await client.post("/v1/embed", headers=auth_hdr, content=b"{not-json")).status_code == 400
                assert (await client.post("/v1/embed", headers=auth_hdr, json=["not-a-dict"])).status_code == 400
                assert (await client.post("/v1/embed", headers=auth_hdr, json={"texts": []})).status_code == 400
                assert (await client.post("/v1/embed", headers=auth_hdr, json={"texts": "scalar"})).status_code == 400
                assert (await client.post("/v1/embed", headers=auth_hdr, json={"texts": ["x"] * 17})).status_code == 400
                assert (await client.post("/v1/embed", headers=auth_hdr, json={"texts": [123]})).status_code == 400
                assert (
                    await client.post("/v1/embed", headers=auth_hdr, json={"texts": ["a" * 16_385]})
                ).status_code == 400
                assert (
                    await client.post("/v1/embed", headers=auth_hdr, json={"texts": ["ok"], "is_query": "yes"})
                ).status_code == 400
                # Extra unknown fields rejected (extra="forbid", L-EMB-2).
                assert (
                    await client.post("/v1/embed", headers=auth_hdr, json={"texts": ["ok"], "extra_field": 1})
                ).status_code == 400

                # 256 KiB HTTP body cap -> 413 (both Content-Length and chunked stream without Content-Length).
                oversized = b'{"texts":["' + (b"x" * (DEFAULT_MAX_EMBED_BODY_BYTES + 64)) + b'"]}'
                r_413 = await client.post(
                    "/v1/embed",
                    headers={**auth_hdr, "Content-Type": "application/json"},
                    content=oversized,
                )
                assert r_413.status_code == 413

                async def _chunked_oversized() -> Any:
                    yield b'{"texts":["'
                    for _ in range(30):
                        yield b"y" * 10_000
                    yield b'"]}'

                r_413_stream = await client.post(
                    "/v1/embed",
                    headers={**auth_hdr, "Content-Type": "application/json"},
                    content=_chunked_oversized(),
                )
                assert r_413_stream.status_code == 413

                # Invalid Content-Length header -> 400.
                r_bad_cl = await client.post(
                    "/v1/embed",
                    headers={**auth_hdr, "Content-Length": "not-an-int"},
                    content=b"{}",
                )
                assert r_bad_cl.status_code == 400
                r_neg_cl = await client.post(
                    "/v1/embed",
                    headers={**auth_hdr, "Content-Length": "-1"},
                    content=b"{}",
                )
                assert r_neg_cl.status_code == 400

                # Prometheus /metrics exposition reports requests, histogram, queue depth, ready workers, restarts.
                metrics_resp = await client.get("/metrics")
                assert metrics_resp.status_code == 200
                assert metrics_resp.headers["content-type"].startswith(CONTENT_TYPE_PROMETHEUS.split(";")[0])
                m_text = metrics_resp.text
                assert 'svc_embed_requests_total{status="200"} 2' in m_text
                assert 'svc_embed_requests_total{status="401"} 5' in m_text
                assert 'svc_embed_requests_total{status="413"} 2' in m_text
                assert 'svc_embed_request_duration_seconds_count{status="200"} 2' in m_text
                assert 'svc_embed_texts_total{mode="query"} 1' in m_text
                assert 'svc_embed_texts_total{mode="document"} 2' in m_text
                assert "svc_embed_workers_ready 2" in m_text
                assert "svc_embed_workers_total 2" in m_text
                assert "svc_embed_queue_depth 0" in m_text
                assert "svc_embed_worker_restarts_total 0" in m_text
        finally:
            await pool.aclose()

        # 5. Graceful degradation when EMBED_ENABLED=false: /readyz=200 (enabled=False, ready=True), /v1/embed=503.
        disabled_pool = EmbeddingWorkerPool(enabled=False, num_workers=2, worker_argv=worker_argv)
        disabled_app = build_svc_embed_app(pool=disabled_pool, internal_token=token, warm_on_startup=False)
        try:
            assert await disabled_pool.start() == 0
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=disabled_app), base_url="http://test"
            ) as client:
                rz_dis = await client.get("/readyz")
                assert rz_dis.status_code == 200
                assert rz_dis.json()["enabled"] is False
                assert rz_dis.json()["ready"] is True
                assert rz_dis.json()["workers_ready"] == 0
                r_dis = await client.post("/v1/embed", headers=auth_hdr, json={"texts": ["hello"]})
                assert r_dis.status_code == 503
        finally:
            await disabled_pool.aclose()

        # 6. Graceful 503 when ONNX weights/runtime are unavailable (ready=False handshake or missing binary).
        fail_ready_argv = _write_fake_embed_worker(tmp_path / "fail_ready.py", fail_ready=True)
        unavail_pool = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=fail_ready_argv)
        unavail_app = build_svc_embed_app(pool=unavail_pool, internal_token=token, warm_on_startup=False)
        try:
            assert await unavail_pool.start() == 0
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=unavail_app), base_url="http://test"
            ) as client:
                assert (await client.get("/healthz")).status_code == 200
                assert (await client.get("/readyz")).status_code == 503
                r_unavail = await client.post("/v1/embed", headers=auth_hdr, json={"texts": ["hello"]})
                assert r_unavail.status_code == 503
        finally:
            await unavail_pool.aclose()

    asyncio.run(_run())


@pytest.mark.invariant
def test_embed_pool_concurrency_env_isolation_and_crash_respawn(tmp_path: Path) -> None:
    """Verify INV-EMBED-POOL-ISOLATED-RECOVERY: K-worker concurrency, queue cap 503, env strip, 4MiB/stderr, respawn, 504."""

    async def _run() -> None:
        # 1. True K-worker concurrency (K=2 workers with 0.25s delay finish 2 concurrent requests in < 0.45s on 2 PIDs).
        slow_argv = _write_fake_embed_worker(tmp_path / "slow_worker.py", delay_seconds=0.25)
        pool_k2 = EmbeddingWorkerPool(
            enabled=True,
            num_workers=2,
            max_queue_depth=4,
            worker_argv=slow_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        try:
            assert await pool_k2.start() == 2
            t0 = time.monotonic()
            res_a, res_b = await asyncio.gather(
                pool_k2.embed(["alpha"]),
                pool_k2.embed(["beta"]),
            )
            elapsed = time.monotonic() - t0
            pid_a = int(struct.unpack("<1024f", base64.b64decode(res_a["embeddings_b64"][0]))[2])
            pid_b = int(struct.unpack("<1024f", base64.b64decode(res_b["embeddings_b64"][0]))[2])
            assert pid_a != pid_b, "K=2 pool must dispatch concurrently to 2 distinct workers (no global pipe lock)"
            assert elapsed < 0.45, f"Expected parallel execution (<0.45s), took {elapsed:.3f}s"
        finally:
            await pool_k2.aclose()

        # 2. Bounded pending queue depth (K=1, max_queue_depth=1): 1 running + 1 queued + 3rd fails fast 503 Retry-After: 1.
        queue_argv = _write_fake_embed_worker(tmp_path / "queue_worker.py", delay_seconds=0.35)
        pool_q = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            max_queue_depth=1,
            worker_argv=queue_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        token = "queue-test-token"
        app_q = build_svc_embed_app(pool=pool_q, internal_token=token, warm_on_startup=False)
        try:
            assert await pool_q.start() == 1
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_q), base_url="http://test") as client:
                hdr = {"Authorization": f"Bearer {token}"}
                t1 = asyncio.create_task(client.post("/v1/embed", headers=hdr, json={"texts": ["first"]}))
                await asyncio.sleep(0.05)
                t2 = asyncio.create_task(client.post("/v1/embed", headers=hdr, json={"texts": ["second"]}))
                await asyncio.sleep(0.05)
                assert pool_q.queue_depth == 1

                # Third concurrent request overflows EMBED_MAX_QUEUE_DEPTH -> immediate 503 + Retry-After: 1.
                r3 = await client.post("/v1/embed", headers=hdr, json={"texts": ["third"]})
                assert r3.status_code == 503
                assert r3.headers.get("retry-after") == "1"

                r1, r2 = await asyncio.gather(t1, t2)
                assert r1.status_code == 200
                assert r2.status_code == 200
                metrics_text = (await client.get("/metrics")).text
                assert "svc_embed_queue_rejected_total 1" in metrics_text
        finally:
            await pool_q.aclose()

        # 3. Minimal secret-stripped subprocess environment (unit + live subprocess echo check).
        dirty_env = {
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "HOME": "/home/factory",
            "HF_HUB_OFFLINE": "1",
            "EMBED_INTERNAL_TOKEN": "super-secret-embed-token",
            "S3_SECRET_ACCESS_KEY": "super-secret-s3-key",
            "S3_ACCESS_KEY_ID": "rustfsadmin",
            "ADMIN_API_TOKEN": "super-secret-admin-token",
            "GITHUB_TOKEN": "example-forge-token-placeholder",
        }
        minimal = _minimal_embed_env(
            model_dir=tmp_path / "models",
            variant="quantized",
            host_env=dirty_env,
            num_workers=2,
            onnx_intra_op_threads=3,
        )
        assert "PATH" in minimal
        assert minimal["EIDOS_SEMANTIC_MODEL_DIR"] == str(tmp_path / "models")
        assert minimal["EIDOS_SEMANTIC_VARIANT"] == "quantized"
        assert "EIDOS_NO_UPDATE_CHECK" not in minimal
        assert minimal["HF_HUB_OFFLINE"] == "1"
        assert minimal["EMBED_ONNX_INTRA_OP_THREADS"] == "3"
        assert minimal["OMP_NUM_THREADS"] == "3"
        assert minimal["OPENBLAS_NUM_THREADS"] == "3"
        assert minimal["MKL_NUM_THREADS"] == "3"
        assert minimal["TOKENIZERS_PARALLELISM"] == "false"
        for secret_key in (
            "EMBED_INTERNAL_TOKEN",
            "S3_SECRET_ACCESS_KEY",
            "S3_ACCESS_KEY_ID",
            "ADMIN_API_TOKEN",
            "GITHUB_TOKEN",
        ):
            assert secret_key not in minimal

        env_worker_argv = _write_fake_embed_worker(tmp_path / "env_worker.py", echo_env_keys=True)
        pool_env = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            onnx_intra_op_threads=2,
            model_dir=tmp_path / "models",
            variant="quantized",
            worker_argv=env_worker_argv,
            host_env=dirty_env,
        )
        try:
            env_res = await pool_env.embed(["check env"])
            child_keys = set(env_res["model_id"].removeprefix("env:").split(","))
            assert "EIDOS_SEMANTIC_MODEL_DIR" in child_keys
            assert "EIDOS_SEMANTIC_VARIANT" in child_keys
            assert "EMBED_ONNX_INTRA_OP_THREADS" in child_keys
            assert "OMP_NUM_THREADS" in child_keys
            assert "OPENBLAS_NUM_THREADS" in child_keys
            assert "MKL_NUM_THREADS" in child_keys
            assert "TOKENIZERS_PARALLELISM" in child_keys
            assert "EIDOS_NO_UPDATE_CHECK" not in child_keys
            for secret_key in ("EMBED_INTERNAL_TOKEN", "S3_SECRET_ACCESS_KEY", "ADMIN_API_TOKEN", "GITHUB_TOKEN"):
                assert secret_key not in child_keys
        finally:
            await pool_env.aclose()

        # 4. 4 MiB StreamReader limit (>64 KiB 16-item batch response) + bounded 4 KiB stderr drain (>128 KiB noise).
        noisy_argv = _write_fake_embed_worker(tmp_path / "noisy_worker.py", noisy_stderr_bytes=131_072)
        pool_large = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=noisy_argv)
        try:
            batch_16 = [f"document chunk {i}" for i in range(16)]
            res_16 = await pool_large.embed(batch_16)
            assert len(res_16["embeddings_b64"]) == 16
            # Verify serialized response exceeded asyncio's 64 KiB default StreamReader limit.
            approx_wire_bytes = sum(len(v) for v in res_16["embeddings_b64"])
            assert approx_wire_bytes > 80_000
            # Verify bounded stderr ring buffer stayed <= 4096 bytes without deadlocking.
            assert pool_large._slots[0].stderr_bytes <= 4096
        finally:
            await pool_large.aclose()

        # 5. Automatic crash respawn + retry once (succeeds transparently on new PID; increments restarts).
        crash_marker = tmp_path / "crashed.once"
        crash_argv = _write_fake_embed_worker(tmp_path / "crash_once.py", crash_once_marker=crash_marker)
        pool_crash = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=crash_argv)
        try:
            assert await pool_crash.start() == 1
            res_recovered = await pool_crash.embed(["recover me"])
            assert len(res_recovered["embeddings_b64"]) == 1
            old_pid = int(crash_marker.read_text(encoding="utf-8"))
            new_pid = int(struct.unpack("<1024f", base64.b64decode(res_recovered["embeddings_b64"][0]))[2])
            assert new_pid != old_pid
            assert pool_crash.total_restarts == 1
        finally:
            await pool_crash.aclose()

        # Double crash (fails twice in a row) -> raises 503 after retry exhaustion.
        always_crash_argv = _write_fake_embed_worker(tmp_path / "always_crash.py", always_crash_on_embed=True)
        pool_crash2 = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=always_crash_argv)
        try:
            with pytest.raises(EmbeddingPoolError) as exc_info:
                await pool_crash2.embed(["boom"])
            assert exc_info.value.status_code == 503
        finally:
            await pool_crash2.aclose()

        # 6. Separate startup vs request timeouts:
        #    a) Slow startup > startup_timeout_seconds -> 503.
        slow_start_argv = _write_fake_embed_worker(tmp_path / "slow_start.py", startup_delay_seconds=1.0)
        pool_slow_start = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=slow_start_argv,
            startup_timeout_seconds=0.15,
            request_timeout_seconds=5.0,
        )
        try:
            with pytest.raises(EmbeddingPoolError) as exc_start:
                await pool_slow_start.embed(["wait"])
            assert exc_start.value.status_code == 503
        finally:
            await pool_slow_start.aclose()

        #    b) Slow embed > request_timeout_seconds (while startup_timeout_seconds is generous) -> 504 + kill & respawn!
        hang_once_marker = tmp_path / "hang.once"
        hang_once_argv = _write_custom_worker(
            tmp_path / "hang_once.py",
            f"""import base64, os, pathlib, struct, sys, time, orjson
marker = pathlib.Path({str(hang_once_marker)!r})
pid = os.getpid()
sys.stdout.write(orjson.dumps({{"ready": True, "model_id": "harrier", "embedding_dim": 4}}).decode() + "\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = orjson.loads(line)
    if req.get("op") == "shutdown":
        break
    if not marker.exists():
        marker.write_text(str(pid), encoding="utf-8")
        time.sleep(5.0)
    vec = [1.0, float(pid), 0.0, 0.0]
    emb = base64.b64encode(struct.pack("<4f", *vec)).decode("ascii")
    sys.stdout.write(orjson.dumps({{"id": req["id"], "model_id": "harrier", "embedding_dim": 4, "embeddings_b64": [emb]}}).decode() + "\\n")
    sys.stdout.flush()
""",
        )
        pool_req_to = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=hang_once_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=0.2,
        )
        try:
            assert await pool_req_to.start() == 1
            with pytest.raises(EmbeddingPoolError) as exc_to:
                await pool_req_to.embed(["hang once"])
            assert exc_to.value.status_code == 504
            # Wait briefly for background respawn, then confirm next request succeeds on a NEW worker PID!
            res_after = await pool_req_to.embed(["after timeout"])
            assert len(res_after["embeddings_b64"]) == 1
            hung_pid = int(hang_once_marker.read_text(encoding="utf-8"))
            fresh_pid = int(struct.unpack("<4f", base64.b64decode(res_after["embeddings_b64"][0]))[1])
            assert fresh_pid != hung_pid
            assert pool_req_to.total_restarts >= 1
        finally:
            await pool_req_to.aclose()

        # 7. Optional startup model-cache sync via SnapshotStore.sync_prefix_to_dir (and fail-open on error).
        storage_root = tmp_path / "rustfs-mock"
        models_dir = tmp_path / "synced-models"
        fs_store = FilesystemSnapshotStore(storage_root)
        await fs_store.put_object_bytes("models/harrier/model.onnx", b"fake-onnx-weights")
        await fs_store.put_object_bytes("models/harrier/tokenizer.json", b'{"vocab": 1}')

        sync_ok = await sync_model_cache_from_store(
            model_dir=models_dir,
            s3_prefix="models/harrier",
            store=fs_store,
        )
        assert sync_ok.attempted is True
        assert sync_ok.succeeded is True
        assert sync_ok.files_downloaded == 2
        assert (models_dir / "model.onnx").read_bytes() == b"fake-onnx-weights"
        assert (models_dir / "tokenizer.json").read_bytes() == b'{"vocab": 1}'

        # Second sync is idempotent (0 new files downloaded).
        sync_noop = await sync_model_cache_from_store(
            model_dir=models_dir,
            s3_prefix="models/harrier",
            store=fs_store,
        )
        assert sync_noop.succeeded is True
        assert sync_noop.files_downloaded == 0

    asyncio.run(_run())


def test_model_sync_edge_cases_and_fail_open(tmp_path: Path) -> None:
    """Verify sync_model_cache_from_store skips unset prefix, handles env config, and fails open on storage errors."""

    async def _run() -> None:
        # Unset prefix -> no-op.
        res_unset = await sync_model_cache_from_store(model_dir=tmp_path / "m", env={})
        assert res_unset.attempted is False
        assert res_unset.succeeded is True

        # Empty model_dir with prefix set -> fail-open warning.
        res_empty_dir = await sync_model_cache_from_store(model_dir="", s3_prefix="models/", env={})
        assert res_empty_dir.attempted is False
        assert res_empty_dir.succeeded is False
        assert res_empty_dir.warning is not None

        # Prefix set without storage env vars -> fail-open warning.
        res_no_storage = await sync_model_cache_from_store(
            model_dir=tmp_path / "m",
            env={"EMBED_MODEL_S3_PREFIX": "models/harrier"},
        )
        assert res_no_storage.attempted is False
        assert res_no_storage.succeeded is False
        assert res_no_storage.warning is not None

        # Invalid storage env config -> fail-open warning (never crashes startup).
        res_bad_s3 = await sync_model_cache_from_store(
            model_dir=tmp_path / "m",
            env={
                "EMBED_MODEL_S3_PREFIX": "models/harrier",
                "STORAGE_BACKEND": "s3",
                "S3_ENDPOINT_URL": "http://rustfs:9000",
            },
        )
        assert res_bad_s3.attempted is True
        assert res_bad_s3.succeeded is False
        assert res_bad_s3.warning is not None

        # Env-driven filesystem store sync downloads and closes cleanly.
        store_dir = tmp_path / "env-store"
        fs = FilesystemSnapshotStore(store_dir)
        await fs.put_object_bytes("models/harrier/config.json", b"{}")
        target_dir = tmp_path / "env-models"
        res_env = await sync_model_cache_from_store(
            env={
                "EMBED_MODEL_S3_PREFIX": "models/harrier",
                "EIDOS_SEMANTIC_MODEL_DIR": str(target_dir),
                "STORAGE_BACKEND": "filesystem",
                "SNAPSHOT_LOCAL_DIR": str(store_dir),
            }
        )
        assert res_env.attempted is True
        assert res_env.succeeded is True
        assert res_env.files_downloaded == 1
        assert (target_dir / "config.json").read_bytes() == b"{}"

        # Raising store -> fail-open with logged warning.
        class _BrokenStore(FilesystemSnapshotStore):
            async def sync_prefix_to_dir(self, prefix: str, target_dir: Path) -> int:
                del prefix, target_dir
                raise StorageError("RustFS unreachable")

        res_err = await sync_model_cache_from_store(
            model_dir=tmp_path / "m2",
            s3_prefix="models/harrier",
            store=_BrokenStore(tmp_path / "broken-root"),
        )
        assert res_err.attempted is True
        assert res_err.succeeded is False
        assert "RustFS unreachable" in (res_err.warning or "")

    asyncio.run(_run())


def test_worker_protocol_edge_cases_and_queue_shutdown(tmp_path: Path) -> None:
    """Cover malformed worker handshakes/responses, queue wait timeout, pool shutdown, and constructor validation."""
    with pytest.raises(ValueError, match="num_workers"):
        EmbeddingWorkerPool(num_workers=0)
    with pytest.raises(ValueError, match="onnx_intra_op_threads"):
        EmbeddingWorkerPool(onnx_intra_op_threads=0)
    with pytest.raises(ValueError, match="onnx_intra_op_threads"):
        EmbeddingWorkerPool(onnx_intra_op_threads=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="max_queue_depth"):
        EmbeddingWorkerPool(max_queue_depth=-1)
    with pytest.raises(ValueError, match="max_batch_size"):
        EmbeddingWorkerPool(max_batch_size=0)
    with pytest.raises(ValueError, match="max_text_chars"):
        EmbeddingWorkerPool(max_text_chars=0)
    with pytest.raises(ValueError, match="startup_timeout_seconds"):
        EmbeddingWorkerPool(startup_timeout_seconds=0)
    with pytest.raises(ValueError, match="request_timeout_seconds"):
        EmbeddingWorkerPool(request_timeout_seconds=0)
    with pytest.raises(ValueError, match="max_body_bytes"):
        build_svc_embed_app(max_body_bytes=0)

    # Default argv builder (when worker_argv is None).
    default_pool = EmbeddingWorkerPool(
        model_dir=tmp_path / "models",
        variant="quantized",
    )
    assert default_pool._build_worker_argv() == [
        sys.executable,
        "-m",
        "svc_embed.services.harrier",
        "--model-dir",
        str((tmp_path / "models").resolve()),
        "--variant",
        "quantized",
    ]
    assert default_pool.is_ready is False
    assert isinstance(EmbeddingPoolOverloadedError(), EmbeddingPoolError)

    async def _run() -> None:
        # Missing executable -> 503.
        p_missing = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=["/nonexistent/eidos-embed-bin"])
        try:
            with pytest.raises(EmbeddingPoolError) as exc_m:
                await p_missing.embed(["hi"])
            assert exc_m.value.status_code == 503
        finally:
            await p_missing.aclose()

        # Immediate EOF before handshake -> 503 with stderr capture.
        eof_argv = _write_custom_worker(
            tmp_path / "eof_worker.py",
            "import sys; sys.stderr.write('boom on boot\\n'); sys.stderr.flush(); raise SystemExit(1)\n",
        )
        p_eof = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=eof_argv)
        try:
            with pytest.raises(EmbeddingPoolError) as exc_eof:
                await p_eof.embed(["hi"])
            assert exc_eof.value.status_code == 503
            assert "boom on boot" in (p_eof.status["last_error"] or "")
        finally:
            await p_eof.aclose()

        # Invalid JSON handshake -> 503.
        bad_hs_argv = _write_custom_worker(tmp_path / "bad_hs.py", "print('not-json', flush=True)\n")
        p_bad_hs = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=bad_hs_argv)
        try:
            with pytest.raises(EmbeddingPoolError) as exc_bhs:
                await p_bad_hs.embed(["hi"])
            assert exc_bhs.value.status_code == 503
        finally:
            await p_bad_hs.aclose()

        # Oversized (>4 MiB) handshake line -> 503.
        huge_hs_argv = _write_custom_worker(
            tmp_path / "huge_hs.py",
            "import sys; sys.stdout.write('x' * (5 * 1024 * 1024) + '\\n'); sys.stdout.flush()\n",
        )
        p_huge_hs = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=huge_hs_argv)
        try:
            with pytest.raises(EmbeddingPoolError) as exc_hhs:
                await p_huge_hs.embed(["hi"])
            assert exc_hhs.value.status_code == 503
        finally:
            await p_huge_hs.aclose()

        # Invalid JSON response, framing mismatch, worker error, bad vector shape, and oversized response line.
        weird_argv = _write_custom_worker(
            tmp_path / "weird.py",
            """import sys, orjson
sys.stdout.write(orjson.dumps({"ready": True, "model_id": "m", "embedding_dim": 4}).decode() + "\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = orjson.loads(line)
    if req.get("op") == "shutdown":
        break
    mode = req["texts"][0]
    if mode == "bad-json":
        sys.stdout.write("{broken\\n")
    elif mode == "bad-id":
        sys.stdout.write(orjson.dumps({"id": "wrong", "embeddings_b64": ["AA=="]}).decode() + "\\n")
    elif mode == "worker-err":
        sys.stdout.write(orjson.dumps({"id": req["id"], "error": "ONNX inference failed"}).decode() + "\\n")
    elif mode == "bad-shape":
        sys.stdout.write(orjson.dumps({"id": req["id"], "embeddings_b64": [123]}).decode() + "\\n")
    elif mode == "huge-resp":
        sys.stdout.write('{"id":"' + req["id"] + '","pad":"' + ("a" * (5 * 1024 * 1024)) + '"}\\n')
    else:
        sys.stdout.write(orjson.dumps({"id": req["id"], "embeddings_b64": ["AA=="]}).decode() + "\\n")
    sys.stdout.flush()
""",
        )
        p_weird = EmbeddingWorkerPool(enabled=True, num_workers=1, worker_argv=weird_argv)
        try:
            for bad_mode in ("bad-json", "bad-id", "worker-err", "bad-shape", "huge-resp"):
                with pytest.raises(EmbeddingPoolError) as exc_w:
                    await p_weird.embed([bad_mode])
                assert exc_w.value.status_code == 503
            # Worker remains usable after protocol errors (respawns cleanly).
            ok_res = await p_weird.embed(["ok"])
            assert ok_res["embeddings_b64"] == ["AA=="]
            assert ok_res["embedding_dim"] == 4
        finally:
            await p_weird.aclose()

        # Queue waiter timeout -> 504 (and active worker keeps running undisturbed), plus aclose rejects queued waiters.
        hold_argv = _write_fake_embed_worker(tmp_path / "hold.py", delay_seconds=0.35)
        p_wait_to = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            max_queue_depth=2,
            worker_argv=hold_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=0.2,
        )
        try:
            assert await p_wait_to.start() == 1
            active = asyncio.create_task(p_wait_to.embed(["active"]))
            await asyncio.sleep(0.03)
            with pytest.raises(EmbeddingPoolError) as exc_qt:
                await p_wait_to.embed(["queued-timeout"])
            assert exc_qt.value.status_code == 504
            with pytest.raises(EmbeddingPoolError):
                await active
        finally:
            await p_wait_to.aclose()

        # Pool closed -> subsequent embed fails 503.
        with pytest.raises(EmbeddingPoolError) as exc_closed:
            await p_wait_to.embed(["after-close"])
        assert exc_closed.value.status_code == 503

        # Pending waiter woken with 503 when aclose() is called during shutdown; active request drains cleanly.
        p_shutdown = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            max_queue_depth=2,
            worker_argv=hold_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        assert await p_shutdown.start() == 1
        t_run = asyncio.create_task(p_shutdown.embed(["running"]))
        await asyncio.sleep(0.05)
        t_wait = asyncio.create_task(p_shutdown.embed(["waiting"]))
        await asyncio.sleep(0.05)
        await p_shutdown.aclose()
        with pytest.raises(EmbeddingPoolError) as exc_sw:
            await t_wait
        assert exc_sw.value.status_code == 503
        run_res = await t_run
        assert len(run_res["embeddings_b64"]) == 1
        assert p_shutdown.workers_ready == 0

        # Cancelling an in-flight RPC kills & respawns the worker so the next caller never hits a framing desync.
        p_cancel = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=hold_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        try:
            assert await p_cancel.start() == 1
            t_cancel = asyncio.create_task(p_cancel.embed(["cancel-me"]))
            await asyncio.sleep(0.05)
            t_cancel.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t_cancel
            after_cancel = await p_cancel.embed(["clean-after-cancel"])
            assert len(after_cancel["embeddings_b64"]) == 1
            assert p_cancel.total_restarts >= 1
        finally:
            await p_cancel.aclose()

    asyncio.run(_run())


def test_create_pool_from_env_lifespan_and_cli_entrypoints(tmp_path: Path) -> None:
    """Verify env config parsing, Starlette lifespan startup/shutdown, serve_svc_embed, and python -m svc_embed."""
    # Typed Pydantic v2 settings validation covers all bounds, finite float guards, and canonical defaults.
    default_settings = load_svc_embed_settings({})
    assert default_settings == SvcEmbedSettings()
    with pytest.raises(ValueError, match="num_workers"):
        SvcEmbedSettings(num_workers=0)
    with pytest.raises(ValueError, match="max_queue_depth"):
        SvcEmbedSettings(max_queue_depth=-1)
    with pytest.raises(ValueError, match="startup_timeout_seconds"):
        SvcEmbedSettings(startup_timeout_seconds=0)
    with pytest.raises(ValueError, match="startup_timeout_seconds"):
        SvcEmbedSettings(startup_timeout_seconds=float("nan"))
    with pytest.raises(ValueError, match="request_timeout_seconds"):
        SvcEmbedSettings(request_timeout_seconds=0)
    with pytest.raises(ValueError, match="request_timeout_seconds"):
        SvcEmbedSettings(request_timeout_seconds=float("inf"))
    with pytest.raises(ValueError, match="max_batch_size"):
        SvcEmbedSettings(max_batch_size=0)
    with pytest.raises(ValueError, match="max_text_chars"):
        SvcEmbedSettings(max_text_chars=0)
    with pytest.raises(ValueError, match="max_body_bytes"):
        SvcEmbedSettings(max_body_bytes=0)
    with pytest.raises(ValueError, match="onnx_intra_op_threads"):
        SvcEmbedSettings(onnx_intra_op_threads=0)
    with pytest.raises(ValueError, match="Integer configuration field"):
        SvcEmbedSettings(onnx_intra_op_threads=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="seed_storage_wait_seconds"):
        SvcEmbedSettings(seed_storage_wait_seconds=-1.0)
    with pytest.raises(ValueError, match="seed_storage_wait_seconds"):
        SvcEmbedSettings(seed_storage_wait_seconds=float("nan"))
    with pytest.raises(ValueError, match="seed_storage_wait_seconds"):
        SvcEmbedSettings(seed_storage_wait_seconds=True)  # type: ignore[arg-type]

    # EmbedRequest strict extra="forbid" and total serialized size guard (L-EMB-2).
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        EmbedRequest.model_validate({"texts": ["ok"], "unexpected": 1})
    with pytest.raises(ValueError, match="maximum serialized size"):
        EmbedRequest(texts=["a" * 16_384] * 16)
    with pytest.raises(ValueError, match="maximum size"):
        EmbedRequest(texts=["\U0001f600" * 16_384] * 5)
    with pytest.raises(ValueError, match="UTF-8"):
        EmbedRequest(texts=["\ud800"])

    # Pydantic v2 API schemas validate expected shapes strictly.
    assert HealthResponse(service=SERVICE_NAME, version="0.1.0").status == "ok"
    assert (
        ReadyResponse(
            status="ready",
            service=SERVICE_NAME,
            enabled=True,
            ready=True,
            workers_ready=1,
            workers_total=2,
            queue_depth=0,
        ).ready
        is True
    )
    assert EmbedRequest(texts=["hello"]).is_query is False
    assert EmbedResponse(model_id="m", embedding_dim=4, embeddings_b64=["AA=="]).embedding_dim == 4
    assert _format_validation_error(RequestValidationError([])) == "Request validation failed."
    assert (
        _format_validation_error(RequestValidationError([{"loc": ("body", "texts"), "msg": "Field required"}]))
        == "texts: Field required"
    )
    assert _format_validation_error(RequestValidationError([{"loc": (), "msg": "Bad body"}])) == "Bad body"

    pool_default = create_pool_from_env({})
    assert pool_default.enabled is True
    assert pool_default.num_workers == 2
    assert pool_default.max_queue_depth == 32
    assert pool_default.startup_timeout_seconds == 120.0
    assert pool_default.request_timeout_seconds == 30.0
    assert pool_default.variant == "quantized"

    pool_custom = create_pool_from_env(
        {
            "EMBED_ENABLED": "false",
            "EMBED_WORKERS": "4",
            "EMBED_ONNX_INTRA_OP_THREADS": "3",
            "EMBED_MAX_QUEUE_DEPTH": "64",
            "EMBED_STARTUP_TIMEOUT_SECONDS": "45.5",
            "EMBED_REQUEST_TIMEOUT_SECONDS": "12.5",
            "EMBED_SEED_STORAGE_WAIT_SECONDS": "42.5",
            "EIDOS_SEMANTIC_MODEL_DIR": "",
            "EIDOS_SEMANTIC_VARIANT": "fp16",
        }
    )
    assert pool_custom.enabled is False
    assert pool_custom.num_workers == 4
    assert pool_custom.onnx_intra_op_threads == 3
    assert pool_custom.max_queue_depth == 64
    assert pool_custom.startup_timeout_seconds == 45.5
    assert pool_custom.request_timeout_seconds == 12.5
    assert pool_custom.model_dir is None
    assert pool_custom.variant == "fp16"
    custom_settings = load_svc_embed_settings(
        {"EMBED_ONNX_INTRA_OP_THREADS": "3", "EMBED_SEED_STORAGE_WAIT_SECONDS": "42.5"}
    )
    assert custom_settings.onnx_intra_op_threads == 3
    assert custom_settings.seed_storage_wait_seconds == 42.5

    with pytest.raises(ValueError, match="EMBED_WORKERS"):
        create_pool_from_env({"EMBED_WORKERS": "abc"})
    with pytest.raises(ValueError, match="EMBED_WORKERS"):
        create_pool_from_env({"EMBED_WORKERS": "0"})
    with pytest.raises(ValueError, match="EMBED_ONNX_INTRA_OP_THREADS"):
        load_svc_embed_settings({"EMBED_ONNX_INTRA_OP_THREADS": "0"})
    with pytest.raises(ValueError, match="EMBED_SEED_STORAGE_WAIT_SECONDS"):
        load_svc_embed_settings({"EMBED_SEED_STORAGE_WAIT_SECONDS": "-5"})
    with pytest.raises(ValueError, match="EMBED_SEED_STORAGE_WAIT_SECONDS"):
        load_svc_embed_settings({"EMBED_SEED_STORAGE_WAIT_SECONDS": "nan"})
    with pytest.raises(ValueError, match="EMBED_REQUEST_TIMEOUT_SECONDS"):
        create_pool_from_env({"EMBED_REQUEST_TIMEOUT_SECONDS": "nope"})
    with pytest.raises(ValueError, match="EMBED_REQUEST_TIMEOUT_SECONDS"):
        create_pool_from_env({"EMBED_REQUEST_TIMEOUT_SECONDS": "inf"})
    with pytest.raises(ValueError, match="EMBED_STARTUP_TIMEOUT_SECONDS"):
        create_pool_from_env({"EMBED_STARTUP_TIMEOUT_SECONDS": "-1"})
    with pytest.raises(ValueError, match="EMBED_STARTUP_TIMEOUT_SECONDS"):
        create_pool_from_env({"EMBED_STARTUP_TIMEOUT_SECONDS": "nan"})

    # Full Starlette lifespan runs model_sync + pool.start() + pool.aclose() cleanly.
    store_root = tmp_path / "store"
    model_dir = tmp_path / "models"
    fs_store = FilesystemSnapshotStore(store_root)
    asyncio.run(fs_store.put_object_bytes("models/v1/weights.onnx", b"onnx"))
    worker_argv = _write_fake_embed_worker(tmp_path / "lifespan_worker.py")
    life_pool = EmbeddingWorkerPool(enabled=True, num_workers=1, model_dir=model_dir, worker_argv=worker_argv)
    life_app = build_svc_embed_app(
        pool=life_pool,
        internal_token="life-token",
        model_store=fs_store,
        model_s3_prefix="models/v1",
        warm_on_startup=True,
    )

    async def _run_lifespan() -> None:
        async with life_app.router.lifespan_context(life_app):
            await asyncio.wait_for(life_app.state.startup_ready_event.wait(), timeout=10.0)
            assert life_app.state.model_sync_result is not None
            assert life_app.state.model_sync_result.files_downloaded == 1
            assert (model_dir / "weights.onnx").read_bytes() == b"onnx"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=life_app), base_url="http://test") as client:
                assert (await client.get("/readyz")).status_code == 200
                res = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer life-token"},
                    json={"texts": ["lifespan ok"]},
                )
                assert res.status_code == 200

    asyncio.run(_run_lifespan())
    assert life_pool.workers_ready == 0

    # serve_svc_embed delegates to uvicorn.run with configured host/port and log_config=None (structured JSON logs).
    with patch("svc_embed.api.app.uvicorn.run") as mock_uvicorn:
        serve_svc_embed(host="127.0.0.1", port=8099)
        mock_uvicorn.assert_called_once()
        _, kwargs = mock_uvicorn.call_args
        assert kwargs["host"] == "127.0.0.1"
        assert kwargs["port"] == 8099
        assert kwargs["access_log"] is False
        assert kwargs["log_config"] is None

    # python -m svc_embed uses stdlib argparse and delegates to serve_svc_embed.
    with (
        patch("svc_embed.api.app.serve_svc_embed") as mock_serve,
        patch.object(sys, "argv", ["svc_embed", "--host", "0.0.0.0", "--port", "8091"]),
    ):
        runpy.run_module("svc_embed.__main__", run_name="__main__")
        mock_serve.assert_called_once_with(host="0.0.0.0", port=8091)

    proc = subprocess.run(
        [sys.executable, "-m", "svc_embed", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--host" in proc.stdout and "--port" in proc.stdout


def test_cancellation_cleanup_no_leaked_pids_and_dead_pool_self_recovery(tmp_path: Path) -> None:
    """Regression test for #27 #2: zero leaked PIDs/stderr tasks on timeout+cancel and dead-pool /readyz self-recovery."""

    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    async def _run() -> None:
        # 1. Worker that hangs on embed and ignores graceful shutdown (simulating wedged ONNX runtime).
        hang_pid_file = tmp_path / "hung.pid"
        hung_argv = _write_custom_worker(
            tmp_path / "hung_worker.py",
            f"""import os, pathlib, sys, time, orjson
pid = os.getpid()
pathlib.Path({str(hang_pid_file)!r}).write_text(str(pid), encoding="utf-8")
sys.stdout.write(orjson.dumps({{"ready": True, "model_id": "harrier", "embedding_dim": 4}}).decode() + "\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = orjson.loads(line)
    if req.get("op") == "shutdown":
        time.sleep(30.0)
        break
    time.sleep(30.0)
""",
        )

        # 1a. Cancel directly inside graceful _terminate_slot_proc (BaseException path): must SIGKILL + reap + cancel stderr.
        pool_term = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=hung_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        try:
            assert await pool_term.start() == 1
            slot = pool_term._slots[0]
            assert slot.proc is not None
            hung_pid = slot.proc.pid
            stderr_task = slot.stderr_task
            assert stderr_task is not None

            term_task = asyncio.create_task(pool_term._terminate_slot_proc(slot, force_kill=False))
            await asyncio.sleep(0.05)
            term_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await term_task

            # Give background reap task a brief moment to finish proc.wait(), then verify PID is dead and stderr_task done.
            for _ in range(40):
                if not _pid_alive(hung_pid) and stderr_task.done():
                    break
                await asyncio.sleep(0.025)
            assert not _pid_alive(hung_pid), f"Leaked worker PID {hung_pid} after cancelled _terminate_slot_proc"
            assert stderr_task.done(), "Leaked stderr_task after cancelled _terminate_slot_proc"
        finally:
            await pool_term.aclose()

        # 1b. Matching timeout + immediate client disconnect cancellation: force-kills immediately, zero leaked PID,
        #     and background respawn restores /readyz to 200 automatically without further /v1/embed calls!
        pool_race = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=hung_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=0.15,
        )
        app_race = build_svc_embed_app(pool=pool_race, internal_token="tok", warm_on_startup=False)
        try:
            assert await pool_race.start() == 1
            first_pid = int(hang_pid_file.read_text(encoding="utf-8"))
            req_task = asyncio.create_task(pool_race.embed(["hang"]))
            await asyncio.sleep(0.155)
            req_task.cancel()
            with pytest.raises((asyncio.CancelledError, EmbeddingPoolError)):
                await req_task

            # Verify original hung PID is dead and a fresh replacement worker comes online on /readyz automatically.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_race), base_url="http://test") as client:
                recovered = False
                for _ in range(80):
                    rz = await client.get("/readyz")
                    if not _pid_alive(first_pid) and rz.status_code == 200 and rz.json()["workers_ready"] == 1:
                        new_pid = int(hang_pid_file.read_text(encoding="utf-8"))
                        if new_pid != first_pid:
                            recovered = True
                            break
                    await asyncio.sleep(0.025)
                assert not _pid_alive(first_pid), f"Leaked hung worker PID {first_pid} after timeout+cancel"
                assert recovered, "Dead pool did not self-recover to /readyz=200 after timeout+cancel"
        finally:
            await pool_race.aclose()

        # 1c. Cancellation mid-_start_slot_proc (slow startup): half-booted worker must be killed & reaped!
        boot_pid_file = tmp_path / "booting.pid"
        slow_boot_argv = _write_custom_worker(
            tmp_path / "slow_boot.py",
            f"""import os, pathlib, time
pathlib.Path({str(boot_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
time.sleep(30.0)
""",
        )
        pool_boot = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=slow_boot_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        try:
            boot_task = asyncio.create_task(pool_boot.embed(["booting"]))
            for _ in range(60):
                if boot_pid_file.exists():
                    break
                await asyncio.sleep(0.025)
            assert boot_pid_file.exists()
            boot_pid = int(boot_pid_file.read_text(encoding="utf-8"))
            boot_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await boot_task
            for _ in range(40):
                if not _pid_alive(boot_pid):
                    break
                await asyncio.sleep(0.025)
            assert not _pid_alive(boot_pid), f"Leaked half-booted worker PID {boot_pid} on CancelledError"
        finally:
            await pool_boot.aclose()

        # 2. Dead-pool self-recovery after protocol error (bad-json) AND external SIGKILL of idle worker.
        flaky_argv = _write_custom_worker(
            tmp_path / "flaky_proto.py",
            """import base64, os, struct, sys, orjson
pid = os.getpid()
sys.stdout.write(orjson.dumps({"ready": True, "model_id": "harrier", "embedding_dim": 4}).decode() + "\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = orjson.loads(line)
    if req.get("op") == "shutdown":
        break
    if req["texts"][0] == "bad-json":
        sys.stdout.write("{broken\\n")
        sys.stdout.flush()
        continue
    emb = base64.b64encode(struct.pack("<4f", 1.0, float(pid), 0.0, 0.0)).decode("ascii")
    sys.stdout.write(orjson.dumps({"id": req["id"], "model_id": "harrier", "embedding_dim": 4, "embeddings_b64": [emb]}).decode() + "\\n")
    sys.stdout.flush()
""",
        )
        pool_rec = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=flaky_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        app_rec = build_svc_embed_app(pool=pool_rec, internal_token="rec-tok", warm_on_startup=False)
        try:
            assert await pool_rec.start() == 1
            assert pool_rec._slots[0].proc is not None
            pid_0 = pool_rec._slots[0].proc.pid

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_rec), base_url="http://test") as client:
                # 2a. Protocol error -> 503 -> automatic background respawn restores /readyz to 200 without another embed!
                bad_res = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer rec-tok"},
                    json={"texts": ["bad-json"]},
                )
                assert bad_res.status_code == 503

                pid_1 = pid_0
                for _ in range(80):
                    rz = await client.get("/readyz")
                    slot_proc = pool_rec._slots[0].proc
                    if rz.status_code == 200 and rz.json()["workers_ready"] == 1 and slot_proc is not None:
                        pid_1 = slot_proc.pid
                        if pid_1 != pid_0:
                            break
                    await asyncio.sleep(0.025)
                assert pid_1 != pid_0, "Slot failed to auto-respawn after protocol error"

                # 2b. External SIGKILL of idle worker -> /readyz triggers recovery and self-heals to 200 with a new PID!
                os.kill(pid_1, signal.SIGKILL)
                proc_1 = pool_rec._slots[0].proc
                assert proc_1 is not None
                await proc_1.wait()
                assert pool_rec.workers_ready == 0

                pid_2 = pid_1
                for _ in range(80):
                    rz = await client.get("/readyz")
                    slot_proc = pool_rec._slots[0].proc
                    if rz.status_code == 200 and rz.json()["workers_ready"] == 1 and slot_proc is not None:
                        pid_2 = slot_proc.pid
                        if pid_2 != pid_1:
                            break
                    await asyncio.sleep(0.025)
                assert pid_2 != pid_1, "Dead idle worker failed to self-recover via /readyz trigger_recovery()"

                ok_after = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer rec-tok"},
                    json={"texts": ["healthy again"]},
                )
                assert ok_after.status_code == 200
        finally:
            await pool_rec.aclose()

    asyncio.run(_run())


def test_non_blocking_harrier_lifespan_backoff_deadline_and_dead_on_boot_recovery(tmp_path: Path) -> None:
    """Verify C3 non-blocking startup, H4 backoff+jitter, M23 single end-to-end deadline, and dead-on-boot recovery."""
    from svc_embed.api.app import _compute_retry_backoff_seconds

    # 1. H4 follow-up: bounded exponential backoff + jitter stays within [0.5 * exp, exp] <= 60s cap.
    for attempt, expected_exp in ((0, 5.0), (1, 10.0), (2, 20.0), (3, 40.0), (4, 60.0), (10, 60.0)):
        samples = [_compute_retry_backoff_seconds(5.0, attempt, max_seconds=60.0) for _ in range(30)]
        assert all((expected_exp * 0.5) <= s <= expected_exp for s in samples)
        assert len(set(samples)) > 1  # non-constant jitter
    assert _compute_retry_backoff_seconds(120.0, 0, max_seconds=60.0) >= 60.0

    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    async def _run() -> None:
        # 2. C3: Slow sync + slow worker startup does NOT block lifespan entry:
        #    /healthz == 200 immediately, /readyz == 503 & /v1/embed == 503 while warming, then /readyz == 200!
        sync_gate = asyncio.Event()
        sync_started = asyncio.Event()

        class _SlowSyncStore(FilesystemSnapshotStore):
            async def sync_prefix_to_dir(self, prefix: str, target_dir: Path) -> int:
                sync_started.set()
                await sync_gate.wait()
                return await super().sync_prefix_to_dir(prefix, target_dir)

        slow_store = _SlowSyncStore(tmp_path / "slow-store")
        await slow_store.put_object_bytes("models/v1/weights.onnx", b"onnx")
        slow_worker_argv = _write_fake_embed_worker(tmp_path / "slow_boot_worker.py", startup_delay_seconds=0.15)
        slow_pool = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            model_dir=tmp_path / "slow-models",
            worker_argv=slow_worker_argv,
            startup_timeout_seconds=10.0,
        )
        slow_app = build_svc_embed_app(
            pool=slow_pool,
            internal_token="slow-tok",
            model_store=slow_store,
            model_s3_prefix="models/v1",
            warm_on_startup=True,
        )
        t_enter = time.monotonic()
        async with slow_app.router.lifespan_context(slow_app):
            enter_elapsed = time.monotonic() - t_enter
            assert enter_elapsed < 0.15, f"Harrier lifespan must yield immediately, blocked for {enter_elapsed:.3f}s"
            await asyncio.wait_for(sync_started.wait(), timeout=2.0)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=slow_app), base_url="http://test") as client:
                # Liveness is 200 immediately while sync/warmup run in background.
                hz = await client.get("/healthz")
                assert hz.status_code == 200
                # Readiness & embed remain 503 while startup is in progress.
                rz_during = await client.get("/readyz")
                assert rz_during.status_code == 503
                assert rz_during.json()["ready"] is False
                emb_during = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer slow-tok"},
                    json={"texts": ["too early"]},
                )
                assert emb_during.status_code == 503
                assert "initializing" in emb_during.json()["error"].lower()

                # Release slow sync gate and wait for background startup + pool warmup to finish.
                sync_gate.set()
                await asyncio.wait_for(slow_app.state.startup_ready_event.wait(), timeout=10.0)

                rz_ready = await client.get("/readyz")
                assert rz_ready.status_code == 200
                assert rz_ready.json()["ready"] is True
                assert rz_ready.json()["workers_ready"] == 1
                emb_ok = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer slow-tok"},
                    json={"texts": ["now ready"]},
                )
                assert emb_ok.status_code == 200
        assert slow_pool.workers_ready == 0

        # 2b. C3 clean cancellation on lifespan shutdown while startup task is still blocked mid-sync/boot!
        cancel_gate = asyncio.Event()
        cancel_started = asyncio.Event()

        class _HungSyncStore(FilesystemSnapshotStore):
            async def head_object(self, key: str) -> Any:
                del key
                cancel_started.set()
                await cancel_gate.wait()
                return None

        cancel_pool = EmbeddingWorkerPool(
            enabled=True, num_workers=1, model_dir=tmp_path / "cancel-models", worker_argv=slow_worker_argv
        )
        cancel_app = build_svc_embed_app(
            pool=cancel_pool,
            internal_token="slow-tok",
            model_store=_HungSyncStore(tmp_path / "hung-store"),
            model_s3_prefix="models/v1",
            warm_on_startup=True,
        )
        async with cancel_app.router.lifespan_context(cancel_app):
            await asyncio.wait_for(cancel_started.wait(), timeout=2.0)
            assert cancel_app.state.startup_task is not None
            assert not cancel_app.state.startup_task.done()
        assert cancel_app.state.startup_task is None
        assert cancel_app.state.startup_in_progress is False
        assert cancel_pool.workers_ready == 0

        # 3. M23 part 1: Single end-to-end deadline across queue wait + worker RPC (no stacked 390s timeouts).
        rpc_delay_argv = _write_fake_embed_worker(tmp_path / "rpc_delay.py", delay_seconds=0.22)
        pool_deadline = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            max_queue_depth=2,
            worker_argv=rpc_delay_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=0.35,
        )
        try:
            assert await pool_deadline.start() == 1
            first_req = asyncio.create_task(pool_deadline.embed(["first"]))
            await asyncio.sleep(0.03)
            # Second request waits ~0.19s in queue, then only has ~0.16s left for a 0.22s RPC -> 504 at ~0.35s total!
            t_second = time.monotonic()
            with pytest.raises(EmbeddingPoolError) as exc_dl:
                await pool_deadline.embed(["second"])
            second_elapsed = time.monotonic() - t_second
            assert exc_dl.value.status_code == 504
            assert second_elapsed < 0.55, f"Stacked timeouts stretched deadline to {second_elapsed:.3f}s (cap 0.35s)"
            res_first = await first_req
            assert len(res_first["embeddings_b64"]) == 1
        finally:
            await pool_deadline.stop()

        # M23 part 1b: Slow cold worker startup inside embed() is bounded by request_timeout_seconds (504, not 10s!).
        slow_boot_pid_file = tmp_path / "deadline_boot.pid"
        slow_boot_argv = _write_custom_worker(
            tmp_path / "deadline_boot.py",
            f"""import os, pathlib, time
pathlib.Path({str(slow_boot_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
time.sleep(5.0)
""",
        )
        pool_start_dl = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=slow_boot_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=0.25,
        )
        try:
            t_s = time.monotonic()
            with pytest.raises(EmbeddingPoolError) as exc_sdl:
                await pool_start_dl.embed(["cold-boot"])
            elapsed_s = time.monotonic() - t_s
            assert exc_sdl.value.status_code == 504
            assert elapsed_s < 0.6
            if slow_boot_pid_file.exists():
                dead_pid = int(slow_boot_pid_file.read_text(encoding="utf-8"))
                for _ in range(20):
                    if not _pid_alive(dead_pid):
                        break
                    await asyncio.sleep(0.02)
                assert not _pid_alive(dead_pid)
        finally:
            await pool_start_dl.stop()

        # 4. M23 part 2: Dead-on-boot worker slot self-recovers automatically via trigger_recovery / backoff respawn!
        ready_marker = tmp_path / "boot_ready.flag"
        flaky_boot_argv = _write_custom_worker(
            tmp_path / "flaky_boot.py",
            f"""import base64, pathlib, struct, sys, orjson
marker = pathlib.Path({str(ready_marker)!r})
if not marker.exists():
    sys.stdout.write(orjson.dumps({{"ready": False, "error": "transient boot failure"}}).decode() + "\\n")
    sys.stdout.flush()
    raise SystemExit(1)
sys.stdout.write(orjson.dumps({{"ready": True, "model_id": "harrier-recovered", "embedding_dim": 4}}).decode() + "\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = orjson.loads(line)
    if req.get("op") == "shutdown":
        break
    emb = base64.b64encode(struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)).decode("ascii")
    sys.stdout.write(orjson.dumps({{"id": req["id"], "model_id": "harrier-recovered", "embedding_dim": 4, "embeddings_b64": [emb]}}).decode() + "\\n")
    sys.stdout.flush()
""",
        )
        pool_dob = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            worker_argv=flaky_boot_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        pool_dob._respawn_retry_delay_seconds = 0.05
        app_dob = build_svc_embed_app(pool=pool_dob, internal_token="dob-tok", warm_on_startup=False)
        try:
            # Initial boot fails (0 ready workers -> dead-on-boot!).
            assert await pool_dob.start() == 0
            assert pool_dob.workers_ready == 0
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_dob), base_url="http://test") as client:
                assert (await client.get("/readyz")).status_code == 503
                # Clear transient boot failure; deferred backoff / trigger_recovery heals the slot automatically!
                ready_marker.write_text("ok", encoding="utf-8")
                healed = False
                for _ in range(80):
                    rz = await client.get("/readyz")
                    if rz.status_code == 200 and rz.json()["workers_ready"] == 1:
                        healed = True
                        break
                    await asyncio.sleep(0.05)
                assert healed, "Dead-on-boot worker slot failed to self-recover automatically"
                assert pool_dob.total_restarts >= 1
                emb_healed = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer dob-tok"},
                    json={"texts": ["recovered from dead-on-boot"]},
                )
                assert emb_healed.status_code == 200
                assert emb_healed.json()["model_id"] == "harrier-recovered"
        finally:
            await pool_dob.stop()

        # 5. M23 regression: with K=2 where one slot fails fast on boot and the other warms slowly (so idle_slots
        #    contains [dead_slot, ready_slot]), callers MUST prefer the warm ready worker (never pop the dead slot),
        #    immediate /readyz must respect initial backoff, and concurrent callers queue behind the warm worker until
        #    the failed slot recovers.
        fail_first_flag = tmp_path / "fail_first_slot.flag"
        recover_flag = tmp_path / "recover_dead_slot.flag"
        partial_boot_argv = _write_custom_worker(
            tmp_path / "partial_boot_k2.py",
            f"""import base64, os, pathlib, struct, sys, time, orjson
fail_first = pathlib.Path({str(fail_first_flag)!r})
recover = pathlib.Path({str(recover_flag)!r})
pid = os.getpid()
is_first = False
try:
    fd = os.open(str(fail_first), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(fd)
    is_first = True
except FileExistsError:
    is_first = False

if is_first or (not recover.exists() and len(list(fail_first.parent.glob("healthy.pid"))) >= 1):
    # Slot that claimed first-failure (and any respawn before recover_flag is created) fails immediately.
    if not recover.exists():
        sys.stdout.write(orjson.dumps({{"ready": False, "error": "slot 0 boot failure"}}).decode() + "\\n")
        sys.stdout.flush()
        raise SystemExit(1)

# Healthy slot warms slightly slower so the dead slot finishes _warm first and lands at the head of idle_slots.
if not recover.exists():
    time.sleep(0.08)
    (fail_first.parent / "healthy.pid").write_text(str(pid), encoding="utf-8")

sys.stdout.write(orjson.dumps({{"ready": True, "model_id": "harrier-k2", "embedding_dim": 4}}).decode() + "\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = orjson.loads(line)
    if req.get("op") == "shutdown":
        break
    time.sleep(0.04)
    emb = base64.b64encode(struct.pack("<4f", 1.0, float(pid), 0.0, 0.0)).decode("ascii")
    sys.stdout.write(orjson.dumps({{"id": req["id"], "model_id": "harrier-k2", "embedding_dim": 4, "embeddings_b64": [emb]}}).decode() + "\\n")
    sys.stdout.flush()
""",
        )
        pool_k2_partial = EmbeddingWorkerPool(
            enabled=True,
            num_workers=2,
            max_queue_depth=4,
            worker_argv=partial_boot_argv,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
        )
        pool_k2_partial._respawn_retry_delay_seconds = 0.25
        app_k2_partial = build_svc_embed_app(pool=pool_k2_partial, internal_token="k2-tok", warm_on_startup=False)
        try:
            assert await pool_k2_partial.start() == 1
            assert pool_k2_partial.workers_ready == 1
            # Verify dead slot actually sits at the head of idle_slots ahead of the warm ready slot.
            assert pool_k2_partial._loop_state is not None
            idle_snapshot = list(pool_k2_partial._loop_state.idle_slots)
            assert len(idle_snapshot) == 2
            assert idle_snapshot[0].is_alive_and_ready is False
            assert idle_snapshot[1].is_alive_and_ready is True
            # Immediate trigger_recovery must respect initial backoff (0 scheduled before retry delay elapses).
            assert pool_k2_partial.trigger_recovery() == 0

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_k2_partial), base_url="http://test"
            ) as client:
                rz_partial = await client.get("/readyz")
                assert rz_partial.status_code == 200
                assert rz_partial.json()["workers_ready"] == 1

                # Both sequential and concurrent POST /v1/embed requests must succeed via the warm worker (never 503).
                hdr = {"Authorization": "Bearer k2-tok"}
                for i in range(3):
                    r_seq = await client.post("/v1/embed", headers=hdr, json={"texts": [f"seq-{i}"]})
                    assert r_seq.status_code == 200
                r_c1, r_c2 = await asyncio.gather(
                    client.post("/v1/embed", headers=hdr, json={"texts": ["conc-1"]}),
                    client.post("/v1/embed", headers=hdr, json={"texts": ["conc-2"]}),
                )
                assert r_c1.status_code == 200
                assert r_c2.status_code == 200

                # Once failure clears, backoff recovery restores both workers (workers_ready == 2).
                recover_flag.write_text("ok", encoding="utf-8")
                both_ready = False
                for _ in range(80):
                    rz_full = await client.get("/readyz")
                    if rz_full.status_code == 200 and rz_full.json()["workers_ready"] == 2:
                        both_ready = True
                        break
                    await asyncio.sleep(0.05)
                assert both_ready, "Second dead-on-boot slot did not recover to workers_ready == 2"
        finally:
            await pool_k2_partial.stop()

    asyncio.run(_run())
