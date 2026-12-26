"""Tests for warm Harrier ONNX stdio embedding worker and POST /v1/embed auth, limits, and 503 fallback."""

from __future__ import annotations

import asyncio
import base64
import struct
import sys
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from index_service import EmbeddingServer, EmbeddingServerError, build_index_http_app
from index_service.services.embeddings import _minimal_embed_env


def _write_fake_embed_worker(
    script_path: Path, *, crash_once_marker: Path | None = None, fail_ready: bool = False
) -> list[str]:
    marker_repr = repr(str(crash_once_marker)) if crash_once_marker is not None else "None"
    code = f"""import base64, pathlib, struct, sys, orjson
fail_ready = {fail_ready!r}
marker = {marker_repr}
if fail_ready:
    sys.stdout.write(orjson.dumps({{"ready": False, "error": "Harrier ONNX weights missing"}}).decode() + "\\n")
    sys.stdout.flush()
    raise SystemExit(1)

sys.stdout.write(orjson.dumps({{"ready": True, "model_id": "microsoft/harrier-oss-v1-270m", "embedding_dim": 1024}}).decode() + "\\n")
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
    if marker and not pathlib.Path(marker).exists():
        pathlib.Path(marker).write_text("crashed", encoding="utf-8")
        raise SystemExit(1)
    texts = req.get("texts") or []
    is_query = bool(req.get("is_query", False))
    tag = 1.0 if is_query else 0.5
    embs = []
    for t in texts:
        vec = [tag, float(len(t))] + [0.0] * 1022
        blob = struct.pack("<1024f", *vec)
        embs.append(base64.b64encode(blob).decode("ascii"))
    sys.stdout.write(orjson.dumps({{
        "id": req.get("id"),
        "model_id": "microsoft/harrier-oss-v1-270m",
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


def test_embed_endpoint_auth_batch_limits_and_fallback(tmp_path: Path) -> None:
    """Verify INV-INDEX-EMBED-BOUNDED-AND-AUTH: Bearer auth, caps, is_query float32 base64, crash recovery, and 503."""

    async def _run() -> None:
        host_env = {
            "FACTORY_API_TOKEN": "admin-tok",
            "INDEX_READ_TOKEN": "read-tok",
        }
        crash_marker = tmp_path / "crashed.once"
        worker_argv = _write_fake_embed_worker(tmp_path / "worker.py", crash_once_marker=crash_marker)
        server = EmbeddingServer(
            enabled=True,
            worker_argv=worker_argv,
            max_batch_size=16,
            max_text_chars=16_384,
        )
        app = build_index_http_app(embedding_server=server, host_env=host_env)
        read_hdr = {"Authorization": "Bearer read-tok"}
        admin_hdr = {"Authorization": "Bearer admin-tok"}

        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # 1. Missing or invalid Bearer token -> 401
                assert (await client.post("/v1/embed", json={"texts": ["hello"]})).status_code == 401
                assert (
                    await client.post("/v1/embed", headers={"Authorization": "Bearer wrong"}, json={"texts": ["hello"]})
                ).status_code == 401

                # 2. First call crashes once and auto-recovers on retry; verify little-endian float32 base64 + is_query=True
                res_q = await client.post(
                    "/v1/embed", headers=read_hdr, json={"texts": ["auth flow"], "is_query": True}
                )
                assert res_q.status_code == 200
                body_q = res_q.json()
                assert body_q["model_id"] == "microsoft/harrier-oss-v1-270m"
                assert body_q["embedding_dim"] == 1024
                raw_q = base64.b64decode(body_q["embeddings_b64"][0])
                assert len(raw_q) == 1024 * 4
                vals_q = struct.unpack("<1024f", raw_q)
                assert vals_q[0] == pytest.approx(1.0)
                assert vals_q[1] == pytest.approx(float(len("auth flow")))

                # 3. Document mode (is_query=False) works with FACTORY_API_TOKEN too
                res_d = await client.post(
                    "/v1/embed",
                    headers=admin_hdr,
                    json={"texts": ["doc one", "doc two"], "is_query": False},
                )
                assert res_d.status_code == 200
                vals_d = struct.unpack("<1024f", base64.b64decode(res_d.json()["embeddings_b64"][0]))
                assert vals_d[0] == pytest.approx(0.5)

                # 4. Batch size cap (>16), empty texts, text length cap (>16384), and body cap (>256 KiB)
                assert (await client.post("/v1/embed", headers=read_hdr, json={"texts": []})).status_code == 400
                assert (await client.post("/v1/embed", headers=read_hdr, json={"texts": ["x"] * 17})).status_code == 400
                assert (
                    await client.post("/v1/embed", headers=read_hdr, json={"texts": ["a" * 16_385]})
                ).status_code == 400
                assert (
                    await client.post("/v1/embed", headers=read_hdr, json={"texts": ["ok"], "is_query": "yes"})
                ).status_code == 400
                oversized = b'{"texts":["' + (b"a" * (260 * 1024)) + b'"]}'
                assert (await client.post("/v1/embed", headers=read_hdr, content=oversized)).status_code == 413

                # 5. Disabled embeddings -> graceful 503
                await server.configure(enabled=False)
                assert (await client.post("/v1/embed", headers=read_hdr, json={"texts": ["hello"]})).status_code == 503
        finally:
            await server.aclose()

        # 6. Missing Harrier ONNX weights -> graceful 503
        missing_argv = _write_fake_embed_worker(tmp_path / "missing_worker.py", fail_ready=True)
        missing_server = EmbeddingServer(enabled=True, worker_argv=missing_argv)
        missing_app = build_index_http_app(embedding_server=missing_server, host_env=host_env)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=missing_app), base_url="http://test"
            ) as client:
                res_503 = await client.post("/v1/embed", headers=read_hdr, json={"texts": ["hello"]})
                assert res_503.status_code == 503
        finally:
            await missing_server.aclose()

    asyncio.run(_run())


def test_embedding_server_validation_status_argv_and_aclose(tmp_path: Path) -> None:
    """Verify constructor bounds, env allowlisting, argv building, status/is_ready, input checks, and idle aclose."""
    with pytest.raises(ValueError, match="max_batch_size"):
        EmbeddingServer(max_batch_size=0)
    with pytest.raises(ValueError, match="max_text_chars"):
        EmbeddingServer(max_text_chars=0)
    with pytest.raises(ValueError, match="timeout_seconds"):
        EmbeddingServer(timeout_seconds=0)
    with pytest.raises(ValueError, match="max_concurrent_requests"):
        EmbeddingServer(max_concurrent_requests=0)

    models_dir = tmp_path / "models"
    env = _minimal_embed_env(model_dir=models_dir)
    assert env["EIDOS_SEMANTIC_MODEL_DIR"] == str(models_dir)
    assert "FACTORY_API_TOKEN" not in env

    srv = EmbeddingServer(enabled=True, eidos_binary="/opt/eidos/bin/eidos", model_dir=models_dir, variant="q4")
    assert srv._build_worker_argv() == [
        "/opt/eidos/bin/eidos",
        "index",
        "embed-worker",
        "--model-dir",
        str(models_dir.resolve()),
        "--variant",
        "q4",
    ]
    assert srv.is_ready is False
    status = srv.status
    assert status["enabled"] is True
    assert status["ready"] is False
    assert status["model_dir"] == str(models_dir.resolve())

    with pytest.raises(EmbeddingServerError) as exc_bool:
        srv.validate_inputs(["ok"], is_query=cast(Any, "yes"))
    assert exc_bool.value.status_code == 400
    with pytest.raises(EmbeddingServerError) as exc_str:
        srv.validate_inputs(cast(Any, "not-a-list"), is_query=False)
    assert exc_str.value.status_code == 400
    with pytest.raises(EmbeddingServerError) as exc_elem:
        srv.validate_inputs(cast(Any, [123]), is_query=False)
    assert exc_elem.value.status_code == 400

    async def _run() -> None:
        # aclose before any embed call exercises the unlocked termination path
        await srv.aclose()
        await srv.configure(enabled=True, model_dir=models_dir)
        await srv.configure(enabled=True, model_dir=tmp_path / "models-v2")
        assert srv.model_dir == (tmp_path / "models-v2").resolve()

    asyncio.run(_run())


def test_embedding_server_startup_protocol_timeout_and_crash_failures(tmp_path: Path) -> None:
    """Verify startup errors, invalid handshakes, framing/JSON/error/vector-count mismatches, timeouts, and pipe errors."""

    async def _run() -> None:
        # 1. Missing binary -> OSError -> 503
        missing_bin = EmbeddingServer(enabled=True, worker_argv=[str(tmp_path / "does-not-exist-bin")])
        with pytest.raises(EmbeddingServerError) as exc_os:
            await missing_bin.embed(["hello"])
        assert exc_os.value.status_code == 503
        assert missing_bin.status["last_error"] is not None

        # 2. Startup timeout -> 503 + kills hung process
        hang_start = _write_custom_worker(tmp_path / "hang_start.py", "import time\ntime.sleep(5)\n")
        slow_srv = EmbeddingServer(enabled=True, worker_argv=hang_start, timeout_seconds=0.1)
        try:
            with pytest.raises(EmbeddingServerError) as exc_t:
                await slow_srv.embed(["hello"])
            assert exc_t.value.status_code == 503
        finally:
            await slow_srv.aclose()

        # 3. Worker exits immediately with stderr and no stdout -> 503 capturing stderr
        exit_early = _write_custom_worker(
            tmp_path / "exit_early.py",
            "import sys\nsys.stderr.write('onnxruntime missing\\n')\nsys.stderr.flush()\nraise SystemExit(2)\n",
        )
        early_srv = EmbeddingServer(enabled=True, worker_argv=exit_early)
        with pytest.raises(EmbeddingServerError) as exc_early:
            await early_srv.embed(["hello"])
        assert exc_early.value.status_code == 503
        assert "onnxruntime missing" in str(early_srv.status["last_error"])

        # 4. Invalid JSON during startup handshake -> 503
        bad_hs = _write_custom_worker(tmp_path / "bad_hs.py", "import sys\nprint('not-json', flush=True)\n")
        bad_hs_srv = EmbeddingServer(enabled=True, worker_argv=bad_hs)
        with pytest.raises(EmbeddingServerError) as exc_hs:
            await bad_hs_srv.embed(["hello"])
        assert exc_hs.value.status_code == 503

        # 5. Non-dict handshake -> 503
        list_hs = _write_custom_worker(tmp_path / "list_hs.py", "print('[]', flush=True)\n")
        list_hs_srv = EmbeddingServer(enabled=True, worker_argv=list_hs)
        with pytest.raises(EmbeddingServerError) as exc_lhs:
            await list_hs_srv.embed(["hello"])
        assert exc_lhs.value.status_code == 503

        # 6. Worker closes stdout on EVERY embed request -> exhausts both attempts and raises 503
        always_crash = _write_custom_worker(
            tmp_path / "always_crash.py",
            "import sys, orjson\n"
            "print(orjson.dumps({'ready': True, 'model_id': 'm', 'embedding_dim': 4}).decode(), flush=True)\n"
            "sys.stdin.readline()\n"
            "raise SystemExit(1)\n",
        )
        crash_srv = EmbeddingServer(enabled=True, worker_argv=always_crash)
        try:
            with pytest.raises(EmbeddingServerError) as exc_crash:
                await crash_srv.embed(["hello"])
            assert exc_crash.value.status_code == 503
        finally:
            await crash_srv.aclose()

        # 7. Request timeout after ready -> 504
        hang_req = _write_custom_worker(
            tmp_path / "hang_req.py",
            "import sys, time, orjson\n"
            "print(orjson.dumps({'ready': True, 'model_id': 'm', 'embedding_dim': 4}).decode(), flush=True)\n"
            "sys.stdin.readline()\n"
            "time.sleep(5)\n",
        )
        timeout_srv = EmbeddingServer(enabled=True, worker_argv=hang_req, timeout_seconds=0.1)
        try:
            with pytest.raises(EmbeddingServerError) as exc_req_t:
                await timeout_srv.embed(["hello"])
            assert exc_req_t.value.status_code == 504
        finally:
            await timeout_srv.aclose()

        # 8. Invalid JSON response on embed -> 503
        bad_resp = _write_custom_worker(
            tmp_path / "bad_resp.py",
            "import sys, orjson\n"
            "print(orjson.dumps({'ready': True, 'model_id': 'm', 'embedding_dim': 4}).decode(), flush=True)\n"
            "sys.stdin.readline()\n"
            "print('{bad json', flush=True)\n",
        )
        bad_resp_srv = EmbeddingServer(enabled=True, worker_argv=bad_resp)
        try:
            with pytest.raises(EmbeddingServerError) as exc_br:
                await bad_resp_srv.embed(["hello"])
            assert exc_br.value.status_code == 503
        finally:
            await bad_resp_srv.aclose()

        # 9. Framing mismatch (wrong id) -> 503
        wrong_id = _write_custom_worker(
            tmp_path / "wrong_id.py",
            "import sys, orjson\n"
            "print(orjson.dumps({'ready': True, 'model_id': 'm', 'embedding_dim': 4}).decode(), flush=True)\n"
            "sys.stdin.readline()\n"
            "print(orjson.dumps({'id': 'other', 'embeddings_b64': ['AA==']}).decode(), flush=True)\n",
        )
        wrong_id_srv = EmbeddingServer(enabled=True, worker_argv=wrong_id)
        try:
            with pytest.raises(EmbeddingServerError) as exc_wid:
                await wrong_id_srv.embed(["hello"])
            assert exc_wid.value.status_code == 503
        finally:
            await wrong_id_srv.aclose()

        # 10. Worker returns explicit error field -> 503
        err_resp = _write_custom_worker(
            tmp_path / "err_resp.py",
            "import sys, orjson\n"
            "print(orjson.dumps({'ready': True, 'model_id': 'm', 'embedding_dim': 4}).decode(), flush=True)\n"
            "req = orjson.loads(sys.stdin.readline())\n"
            "print(orjson.dumps({'id': req['id'], 'error': 'model OOM'}).decode(), flush=True)\n",
        )
        err_srv = EmbeddingServer(enabled=True, worker_argv=err_resp)
        try:
            with pytest.raises(EmbeddingServerError) as exc_er:
                await err_srv.embed(["hello"])
            assert exc_er.value.status_code == 503
            assert "model OOM" in str(err_srv.status["last_error"])
        finally:
            await err_srv.aclose()

        # 11. Worker returns wrong vector count -> 503
        wrong_cnt = _write_custom_worker(
            tmp_path / "wrong_cnt.py",
            "import sys, orjson\n"
            "print(orjson.dumps({'ready': True, 'model_id': 'm', 'embedding_dim': 4}).decode(), flush=True)\n"
            "req = orjson.loads(sys.stdin.readline())\n"
            "print(orjson.dumps({'id': req['id'], 'embeddings_b64': []}).decode(), flush=True)\n",
        )
        cnt_srv = EmbeddingServer(enabled=True, worker_argv=wrong_cnt)
        try:
            with pytest.raises(EmbeddingServerError) as exc_cnt:
                await cnt_srv.embed(["hello"])
            assert exc_cnt.value.status_code == 503
        finally:
            await cnt_srv.aclose()

        # 12. BrokenPipeError on first attempt auto-recovers via worker restart on second attempt;
        #     and BrokenPipeError on stdin shutdown triggers kill fallback in _terminate_proc.
        ok_argv = _write_fake_embed_worker(tmp_path / "ok_worker.py")
        pipe_srv = EmbeddingServer(enabled=True, worker_argv=ok_argv)
        try:
            first = await pipe_srv.embed(["warm"])
            assert len(first["embeddings_b64"]) == 1
            assert pipe_srv.is_ready is True

            class _BrokenStdin:
                def is_closing(self) -> bool:
                    return False

                def write(self, _data: bytes) -> None:
                    raise BrokenPipeError("simulated broken pipe")

                async def drain(self) -> None:
                    raise BrokenPipeError("simulated broken pipe")

                def close(self) -> None:
                    pass

            assert pipe_srv._proc is not None
            pipe_srv._proc.stdin = cast(Any, _BrokenStdin())
            recovered = await pipe_srv.embed(["after-pipe-break"])
            assert len(recovered["embeddings_b64"]) == 1
        finally:
            await pipe_srv.aclose()

        # 13. HTTP /v1/embed when embedding_server=None, invalid JSON, non-dict JSON, non-list texts, and lifespan
        host_env = {"FACTORY_API_TOKEN": "admin-tok", "INDEX_READ_TOKEN": "read-tok"}
        read_hdr = {"Authorization": "Bearer read-tok"}
        no_emb_app = build_index_http_app(embedding_server=None, host_env=host_env)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=no_emb_app), base_url="http://test") as client:
            health = await client.get("/healthz")
            assert health.status_code == 200
            assert health.json()["embeddings_enabled"] is False
            assert (await client.post("/v1/embed", headers=read_hdr, json={"texts": ["x"]})).status_code == 503

        live_srv = EmbeddingServer(enabled=True, worker_argv=ok_argv)
        live_app = build_index_http_app(embedding_server=live_srv, host_env=host_env)
        async with (
            live_app.router.lifespan_context(live_app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=live_app), base_url="http://test") as client,
        ):
            assert (await client.post("/v1/embed", headers=read_hdr, content=b"{bad")).status_code == 400
            assert (await client.post("/v1/embed", headers=read_hdr, json=["not-dict"])).status_code == 400
            assert (await client.post("/v1/embed", headers=read_hdr, json={"texts": "not-list"})).status_code == 400
            ok_res = await client.post("/v1/embed", headers=read_hdr, json={"texts": ["hi"]})
            assert ok_res.status_code == 200
            health_live = await client.get("/healthz")
            assert health_live.status_code == 200
            assert health_live.json()["embeddings_ready"] is True
        # Lifespan exit closes embedding_server cleanly
        assert live_srv.is_ready is False

    asyncio.run(_run())


def test_embedding_server_large_batch_stream_limit_stderr_drain_and_disable_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression tests for Findings #2 (16x1024 batch >64KiB + ValueError->503) and #3 (stderr drain + disable race)."""
    import index_service.services.embeddings as emb_mod

    async def _run() -> None:
        host_env = {"FACTORY_API_TOKEN": "admin-tok", "INDEX_READ_TOKEN": "read-tok"}
        read_hdr = {"Authorization": "Bearer read-tok"}

        # 1. Finding #2: full 16-text 1024-dim batch (~88 KiB JSON line > default 64 KiB StreamReader limit) succeeds 200
        ok_argv = _write_fake_embed_worker(tmp_path / "batch16_worker.py")
        srv16 = EmbeddingServer(enabled=True, worker_argv=ok_argv, max_batch_size=16)
        app16 = build_index_http_app(embedding_server=srv16, host_env=host_env)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app16), base_url="http://test") as client:
                res16 = await client.post(
                    "/v1/embed",
                    headers=read_hdr,
                    json={"texts": [f"document-{i}" for i in range(16)], "is_query": False},
                )
                assert res16.status_code == 200
                body16 = res16.json()
                assert len(body16["embeddings_b64"]) == 16
                assert body16["embedding_dim"] == 1024
        finally:
            await srv16.aclose()

        # 2. Finding #2: oversized stdout line (> stream limit) raises clean 503 (never 500) and terminates worker
        oversized_resp = _write_custom_worker(
            tmp_path / "huge_line.py",
            "import sys, orjson\n"
            "print(orjson.dumps({'ready': True, 'model_id': 'm', 'embedding_dim': 4}).decode(), flush=True)\n"
            "req = orjson.loads(sys.stdin.readline())\n"
            "print(orjson.dumps({'id': req['id'], 'embeddings_b64': ['A' * 4096]}).decode(), flush=True)\n",
        )
        with monkeypatch.context() as mp:
            mp.setattr(emb_mod, "_SUBPROCESS_STREAM_LIMIT_BYTES", 256)
            limit_srv = EmbeddingServer(enabled=True, worker_argv=oversized_resp)
            try:
                with pytest.raises(EmbeddingServerError) as exc_lim:
                    await limit_srv.embed(["hello"])
                assert exc_lim.value.status_code == 503
                assert limit_srv.is_ready is False
            finally:
                await limit_srv.aclose()

            # Also verify oversized handshake line raises clean 503
            oversized_hs = _write_custom_worker(
                tmp_path / "huge_hs.py",
                "import orjson\nprint(orjson.dumps({'ready': True, 'pad': 'X' * 4096}).decode(), flush=True)\n",
            )
            hs_lim_srv = EmbeddingServer(enabled=True, worker_argv=oversized_hs)
            try:
                with pytest.raises(EmbeddingServerError) as exc_hs_lim:
                    await hs_lim_srv.embed(["hello"])
                assert exc_hs_lim.value.status_code == 503
            finally:
                await hs_lim_srv.aclose()

        # 3. Finding #3: noisy worker emitting >100 KiB on stderr never deadlocks and ring buffer stays bounded <= 4 KiB
        noisy_stderr = _write_custom_worker(
            tmp_path / "noisy_stderr.py",
            "import sys, orjson\n"
            "print(orjson.dumps({'ready': True, 'model_id': 'm', 'embedding_dim': 2}).decode(), flush=True)\n"
            "for line in sys.stdin:\n"
            "    req = orjson.loads(line)\n"
            "    if req.get('op') == 'shutdown':\n"
            "        break\n"
            "    for i in range(100):\n"
            "        sys.stderr.write(f'ORT warning {i:03d}: ' + ('W' * 1200) + '\\n')\n"
            "    sys.stderr.flush()\n"
            "    print(orjson.dumps({'id': req['id'], 'model_id': 'm', 'embedding_dim': 2, 'embeddings_b64': ['AAAAAAAA']}).decode(), flush=True)\n",
        )
        noisy_srv = EmbeddingServer(enabled=True, worker_argv=noisy_stderr, timeout_seconds=10.0)
        try:
            out = await asyncio.wait_for(noisy_srv.embed(["ping"]), timeout=5.0)
            assert len(out["embeddings_b64"]) == 1
            await asyncio.sleep(0.05)
            assert noisy_srv._stderr_bytes <= emb_mod._MAX_STDERR_BUFFER_BYTES
        finally:
            await noisy_srv.aclose()

        # 4. Finding #3: configure(enabled=False) while an embed() is queued on pipe_lock fails closed with 503 without respawn
        race_srv = EmbeddingServer(enabled=True, worker_argv=ok_argv)
        try:
            _, pipe_lock = race_srv._get_locks()
            async with pipe_lock:
                queued_embed = asyncio.create_task(race_srv.embed(["queued-while-disabling"]))
                await asyncio.sleep(0.02)
                race_srv.enabled = False
            with pytest.raises(EmbeddingServerError) as exc_dis:
                await queued_embed
            assert exc_dis.value.status_code == 503
            assert race_srv._proc is None
        finally:
            await race_srv.aclose()

    asyncio.run(_run())
