"""Tests for ReadOnlyIndexService and its Bearer-authenticated ASGI HTTP endpoints."""

from __future__ import annotations

import asyncio
import stat
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from eidos_factory.index_service import IndexServiceError, ReadOnlyIndexService, build_index_http_app


def _write_fake_eidos(tmp_path: Path) -> str:
    script = tmp_path / "fake_eidos"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "assert 'FACTORY_API_TOKEN' not in os.environ, 'leaked FACTORY_API_TOKEN'\n"
        "args = sys.argv[1:]\n"
        "if 'fail-now' in args:\n"
        "    sys.stderr.write('secret-internal-stderr')\n"
        "    sys.exit(2)\n"
        "if 'bad-json' in args:\n"
        "    print('not json')\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'ok': True, 'argv': args}))\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def test_index_service_blocks_injection_and_serves_queries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-INDEX-NO-FLAG-OR-PATH-INJECTION and Bearer-authenticated HTTP queries."""
    monkeypatch.setenv("FACTORY_API_TOKEN", "must-not-leak-to-subprocess")
    fake_bin = _write_fake_eidos(tmp_path)
    svc = ReadOnlyIndexService(tmp_path, eidos_binary=fake_bin, max_concurrent_queries=2)

    ctx = svc.get_context(files=["./src/app.py"], component="CMP-A", tier="deep")
    assert ctx["argv"] == ["context", "--tier", "deep", "--json", "-f", "src/app.py", "-c", "CMP-A"]

    blast = svc.get_blast_radius("CNT-FACTORY-DB", depth=2, min_confidence="observed")
    assert blast["argv"] == [
        "index",
        "blast-radius",
        "--depth",
        "2",
        "--min-confidence",
        "observed",
        "--json",
        "--",
        "CNT-FACTORY-DB",
    ]

    # Leading-dash flags, ./- bypass, comma/brace/glob/newline injection, NUL bytes, absolute paths, and traversal rejected.
    for bad_file in (
        "--help",
        "./--help",
        "./-p",
        "./--path=/tmp/evil",
        "../etc/passwd",
        "..\\etc\\passwd",
        "/etc/passwd",
        "a\x00b.py",
        "a\nb.py",
        "a\rb.py",
        "src/a.py\n",
        "",
        "src/a.py,--help",
        "src/a.py,../etc/passwd",
        "src/{a,../b}.py",
        "src/*.py",
        "src/?.py",
        "src/[a-z].py",
    ):
        with pytest.raises(IndexServiceError):
            svc.get_context(files=[bad_file])
    for bad_target in (
        "--rm",
        "./--help",
        "./--path=/tmp/evil",
        "../escape",
        "..\\escape",
        "/abs/path",
        "CMP-A,--help",
        "CMP-A,-x",
        "CMP-A\r",
        "CMP-*",
    ):
        with pytest.raises(IndexServiceError):
            svc.get_blast_radius(bad_target)
    with pytest.raises(IndexServiceError, match="single component"):
        svc.get_context(components=["CMP-A", "CMP-B"])
    with pytest.raises(IndexServiceError, match="not both"):
        svc.get_context(component="CMP-A", components=["CMP-B"])
    with pytest.raises(IndexServiceError, match="At most 200"):
        svc.get_context(files=[f"src/f{i}.py" for i in range(201)])

    # Symlink escaping repo_path is rejected for both get_context and root-level get_blast_radius.
    outside = tmp_path.parent / f"outside-{tmp_path.name}.txt"
    outside.write_text("secret", encoding="utf-8")
    link = tmp_path / "escape_link.txt"
    link.symlink_to(outside)
    try:
        with pytest.raises(IndexServiceError, match="escapes repository root"):
            svc.get_context(files=["escape_link.txt"])
        with pytest.raises(IndexServiceError, match="escapes repository root"):
            svc.get_blast_radius("escape_link.txt")
    finally:
        link.unlink(missing_ok=True)
        outside.unlink(missing_ok=True)

    with pytest.raises(IndexServiceError, match="tier"):
        bad_tier: Any = "invalid"
        svc.get_context(component="CMP-A", tier=bad_tier)
    with pytest.raises(IndexServiceError, match="at least one"):
        svc.get_context()
    with pytest.raises(IndexServiceError, match="depth"):
        svc.get_blast_radius("CMP-A", depth=5)
    with pytest.raises(IndexServiceError, match="depth"):
        svc.get_blast_radius("CMP-A", depth=True)
    with pytest.raises(IndexServiceError, match="min_confidence"):
        bad_conf: Any = "bogus"
        svc.get_blast_radius("CMP-A", min_confidence=bad_conf)
    with pytest.raises(IndexServiceError, match="exited 2"):
        svc.get_blast_radius("fail-now")
    with pytest.raises(IndexServiceError, match="invalid JSON"):
        svc.get_blast_radius("bad-json")
    with pytest.raises(ValueError, match="timeout_seconds"):
        ReadOnlyIndexService(tmp_path, timeout_seconds=0)
    with pytest.raises(ValueError, match="max_concurrent_queries"):
        ReadOnlyIndexService(tmp_path, max_concurrent_queries=0)
    with pytest.raises(ValueError, match="max_body_bytes"):
        build_index_http_app(svc, max_body_bytes=0)

    slow_script = tmp_path / "slow_eidos"
    slow_script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(3)\n", encoding="utf-8")
    slow_script.chmod(slow_script.stat().st_mode | stat.S_IEXEC)
    slow_svc = ReadOnlyIndexService(tmp_path, eidos_binary=str(slow_script), timeout_seconds=1)
    with pytest.raises(IndexServiceError) as exc_info:
        slow_svc.get_blast_radius("CMP-A")
    assert exc_info.value.status_code == 504

    app = build_index_http_app(
        svc, api_token_env="FACTORY_API_TOKEN", max_body_bytes=512, host_env={"FACTORY_API_TOKEN": "tok-123"}
    )
    app_unset = build_index_http_app(svc, api_token_env="FACTORY_API_TOKEN", host_env={"FACTORY_API_TOKEN": "   "})

    async def _http_checks() -> None:
        # Async timeout kills child subprocess and maps to 504
        with pytest.raises(IndexServiceError) as async_exc:
            await slow_svc.aget_blast_radius("CMP-A")
        assert async_exc.value.status_code == 504

        # Concurrent async queries respect max_concurrent_queries semaphore cleanly
        r1, r2, r3 = await asyncio.gather(
            svc.aget_context(component="CMP-A"),
            svc.aget_blast_radius("CMP-A", depth=1),
            svc.aget_context(files=["src/a.py"]),
        )
        assert r1["ok"] is True and r2["ok"] is True and r3["ok"] is True

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.post("/v1/context", json={"component": "CMP-A"})).status_code == 401
            assert (
                await client.post(
                    "/v1/context",
                    headers={"Authorization": "Bearer wrong"},
                    json={"component": "CMP-A"},
                )
            ).status_code == 401

            headers = {"Authorization": "Bearer tok-123"}
            ok_ctx = await client.post("/v1/context", headers=headers, json={"files": ["src/a.py"]})
            assert ok_ctx.status_code == 200 and ok_ctx.json()["ok"] is True

            bad_ctx = await client.post("/v1/context", headers=headers, json={"files": ["./--help"]})
            assert bad_ctx.status_code == 400

            oversized = await client.post("/v1/context", headers=headers, content=b"x" * 600)
            assert oversized.status_code == 413

            # Subprocess failure returns 502 with generic message (never leaking stderr)
            sub_fail = await client.post("/v1/blast-radius", headers=headers, json={"target": "fail-now"})
            assert sub_fail.status_code == 502
            assert "secret-internal-stderr" not in sub_fail.text

            ok_br = await client.post("/v1/blast-radius", headers=headers, json={"target": "CMP-A", "depth": 1})
            assert ok_br.status_code == 200 and ok_br.json()["ok"] is True

            assert (
                await client.post("/v1/blast-radius", headers=headers, json={"target": "CMP-A", "depth": True})
            ).status_code == 400
            assert (await client.post("/v1/blast-radius", headers=headers, content=b"{bad")).status_code == 400

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_unset), base_url="http://test") as client:
            assert (
                await client.post("/v1/context", headers={"Authorization": "Bearer    "}, json={"component": "CMP-A"})
            ).status_code == 401
            assert (
                await client.post("/v1/blast-radius", headers={"Authorization": "Bearer tok-123"}, json={"target": "A"})
            ).status_code == 401

    asyncio.run(_http_checks())
