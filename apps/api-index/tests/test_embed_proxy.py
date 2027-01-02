"""Embedding proxy tests binding INV-API-EMBED-PROXY-AUTH-RATELIMIT."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import orjson
import pytest
from fastapi.testclient import TestClient

from api_index import EmbedProxyClient, build_api_index_app
from api_index.services.auth import TokenRateLimiter, generate_api_token
from factory_core.storage import FilesystemSnapshotStore

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_tests_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


@pytest.mark.invariant
def test_embed_proxy_auth_rate_limit_and_internal_token_forwarding(tmp_path: Path) -> None:
    """INV-API-EMBED-PROXY-AUTH-RATELIMIT: auth -> per-token rate limit -> 256 KiB cap -> internal token only -> 503."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")

    client_plain, client_prefix, client_hash = generate_api_token("read")
    asyncio.run(
        store.create_api_token(
            name="embed-caller",
            token_prefix=client_prefix,
            token_hash=client_hash,
            role="read",
            scope_mode="all_repos",
            rate_limit_rpm=2,
        )
    )

    seen_requests: list[tuple[str, str, dict[str, Any]]] = []
    upstream_mode: dict[str, Any] = {"status": 200}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readyz":
            return httpx.Response(
                200,
                json={
                    "enabled": True,
                    "ready": True,
                    "workers_ready": 2,
                    "workers_total": 2,
                    "model_id": "harrier-test",
                    "embedding_dim": 4,
                },
            )
        auth_header = request.headers.get("authorization", "")
        body = orjson.loads(request.content)
        seen_requests.append((request.url.path, auth_header, body))
        mode = upstream_mode["status"]
        if mode == "connect_error":
            raise httpx.ConnectError("connection refused")
        if mode == "timeout":
            raise httpx.ReadTimeout("timed out")
        if mode == 503:
            return httpx.Response(503, json={"error": "queue full"}, headers={"Retry-After": "1"})
        if mode == 504:
            return httpx.Response(504, json={"error": "worker timeout"})
        if mode == 401:
            return httpx.Response(401, json={"error": "bad internal token"})
        if mode == "malformed":
            return httpx.Response(200, json={"model_id": "x"})
        return httpx.Response(
            200,
            json={
                "model_id": "harrier-test",
                "embedding_dim": 4,
                "embeddings_b64": ["AAAAAAAAAAAAAAAAAAAAAA==" for _ in body["texts"]],
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    embed_proxy = EmbedProxyClient(
        base_url="http://svc-embed.internal:8082",
        internal_token="internal-embed-secret-xyz",
        http_client=mock_http,
    )

    clock_val = [100.0]
    limiter = TokenRateLimiter(monotonic_clock=lambda: clock_val[0])
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        rate_limiter=limiter,
        embed_proxy=embed_proxy,
        bootstrap_admin_token="bootstrap-admin-secret",
    )

    with TestClient(app) as client:
        # 1. Missing/invalid auth -> 401
        assert client.post("/v1/embed", json={"texts": ["hello"]}).status_code == 401
        assert (
            client.post("/v1/embed", json={"texts": ["hello"]}, headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )

        # 2. Valid request forwards EMBED_INTERNAL_TOKEN and NEVER leaks client Bearer token!
        resp1 = client.post(
            "/v1/embed",
            json={"texts": ["hello world"], "is_query": True},
            headers={"Authorization": f"Bearer {client_plain}"},
        )
        assert resp1.status_code == 200
        assert resp1.json() == {
            "model_id": "harrier-test",
            "embedding_dim": 4,
            "embeddings_b64": ["AAAAAAAAAAAAAAAAAAAAAA=="],
        }
        assert len(seen_requests) == 1
        path, forwarded_auth, forwarded_body = seen_requests[0]
        assert path == "/v1/embed"
        assert forwarded_auth == "Bearer internal-embed-secret-xyz"
        assert client_plain not in forwarded_auth
        assert forwarded_body == {"texts": ["hello world"], "is_query": True}

        # 3. 2nd request within limit succeeds; 3rd request hits 429 + Retry-After!
        resp2 = client.post(
            "/v1/embed",
            json={"texts": ["second"]},
            headers={"Authorization": f"Bearer {client_plain}"},
        )
        assert resp2.status_code == 200

        resp3 = client.post(
            "/v1/embed",
            json={"texts": ["third"]},
            headers={"Authorization": f"Bearer {client_plain}"},
        )
        assert resp3.status_code == 429
        assert int(resp3.headers["retry-after"]) >= 1
        assert resp3.headers["x-ratelimit-limit"] == "2"

        # Advance clock to refill bucket
        clock_val[0] += 120.0

        # 4. Oversized body (>256 KiB) rejected with 413 before proxying
        big_body = b'{"texts":["' + (b"x" * (260 * 1024)) + b'"]}'
        resp_413 = client.post(
            "/v1/embed",
            content=big_body,
            headers={"Authorization": "Bearer bootstrap-admin-secret", "Content-Type": "application/json"},
        )
        assert resp_413.status_code == 413

        # 5. Input validation errors -> 400
        admin_h = {"Authorization": "Bearer bootstrap-admin-secret"}
        assert client.post("/v1/embed", json={"texts": []}, headers=admin_h).status_code == 400
        assert client.post("/v1/embed", json={"texts": ["x"] * 17}, headers=admin_h).status_code == 400
        assert client.post("/v1/embed", json={"texts": ["x" * 16385]}, headers=admin_h).status_code == 400
        assert client.post("/v1/embed", json={"texts": [123]}, headers=admin_h).status_code == 400
        assert client.post("/v1/embed", json={"texts": ["ok"], "is_query": "yes"}, headers=admin_h).status_code == 400

        # 6. Upstream 503 propagates 503 + Retry-After
        upstream_mode["status"] = 503
        resp_503 = client.post("/v1/embed", json={"texts": ["ok"]}, headers=admin_h)
        assert resp_503.status_code == 503
        assert resp_503.headers["retry-after"] == "1"

        # 7. Upstream timeout / connect error / internal auth error / malformed payload
        upstream_mode["status"] = "timeout"
        assert client.post("/v1/embed", json={"texts": ["ok"]}, headers=admin_h).status_code == 504
        upstream_mode["status"] = 504
        assert client.post("/v1/embed", json={"texts": ["ok"]}, headers=admin_h).status_code == 504
        upstream_mode["status"] = "connect_error"
        assert client.post("/v1/embed", json={"texts": ["ok"]}, headers=admin_h).status_code == 503
        upstream_mode["status"] = 401
        assert client.post("/v1/embed", json={"texts": ["ok"]}, headers=admin_h).status_code == 503
        upstream_mode["status"] = "malformed"
        assert client.post("/v1/embed", json={"texts": ["ok"]}, headers=admin_h).status_code == 502

        # 8. Server settings enable_embeddings=False -> 503
        upstream_mode["status"] = 200
        asyncio.run(store.update_server_settings(enable_embeddings=False))
        resp_disabled = client.post("/v1/embed", json={"texts": ["ok"]}, headers=admin_h)
        assert resp_disabled.status_code == 503

    asyncio.run(mock_http.aclose())


def test_embed_proxy_unconfigured_and_health_checks(tmp_path: Path) -> None:
    """Unconfigured EmbedProxyClient returns 503 and structured EmbedHealthStatus cleanly."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    unconfigured = EmbedProxyClient(base_url=None, internal_token=None)
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        embed_proxy=unconfigured,
        bootstrap_admin_token="admin-tok",
    )
    with TestClient(app) as client:
        resp = client.post("/v1/embed", json={"texts": ["hi"]}, headers={"Authorization": "Bearer admin-tok"})
        assert resp.status_code == 503

    health = asyncio.run(unconfigured.check_health(embeddings_enabled_setting=True))
    assert health.configured is False
    assert health.healthy is False

    # Configured URL but missing internal token also fails closed (503)
    no_tok = EmbedProxyClient(base_url="http://svc-embed:8082", internal_token="")
    app_no_tok = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        embed_proxy=no_tok,
        bootstrap_admin_token="admin-tok",
    )
    with TestClient(app_no_tok) as client:
        resp2 = client.post("/v1/embed", json={"texts": ["hi"]}, headers={"Authorization": "Bearer admin-tok"})
        assert resp2.status_code == 503

    # from_env parsing, invalid base_url, and check_health error / non-JSON / upstream 400/413/500 paths
    with pytest.raises(ValueError, match="EMBED_SERVICE_URL"):
        EmbedProxyClient(base_url="ftp://invalid")

    parsed_client = EmbedProxyClient.from_env(
        {
            "EMBED_SERVICE_URL": "http://svc-embed.local:8082/",
            "EMBED_INTERNAL_TOKEN": "tok",
            "EMBED_REQUEST_TIMEOUT_SECONDS": "not-a-float",
            "EMBED_HEALTH_TIMEOUT_SECONDS": "0.1",
        }
    )
    assert parsed_client.base_url == "http://svc-embed.local:8082"
    assert parsed_client.timeout_seconds == 35.0
    asyncio.run(parsed_client.aclose())

    explicit_proxy_timeout = EmbedProxyClient.from_env(
        {
            "EMBED_SERVICE_URL": "http://svc-embed.local:8082",
            "EMBED_INTERNAL_TOKEN": "tok",
            "EMBED_PROXY_TIMEOUT_SECONDS": "42",
            "EMBED_REQUEST_TIMEOUT_SECONDS": "30",
        }
    )
    assert explicit_proxy_timeout.timeout_seconds == 42.0
    asyncio.run(explicit_proxy_timeout.aclose())

    def _edge_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readyz":
            if request.headers.get("x-mode") == "err":
                raise httpx.ConnectError("down")
            return httpx.Response(503, content=b"not-json")
        body = orjson.loads(request.content)
        first = body["texts"][0]
        if first == "bad-json":
            return httpx.Response(200, content=b"not-json")
        if first == "list-json":
            return httpx.Response(200, json=["not-a-dict"])
        if first == "400":
            return httpx.Response(400, json={"detail": "bad batch"})
        if first == "413":
            return httpx.Response(413, json={"message": "too big"})
        return httpx.Response(500, content=b"boom")

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_edge_handler))
    edge_proxy = EmbedProxyClient(
        base_url="http://svc-embed:8082",
        internal_token="tok",
        http_client=mock_http,
    )
    health_503 = asyncio.run(edge_proxy.check_health())
    assert health_503.healthy is False
    assert health_503.error is not None and "503" in health_503.error

    app_edge = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        embed_proxy=edge_proxy,
        bootstrap_admin_token="admin-tok",
    )
    with TestClient(app_edge) as client:
        h = {"Authorization": "Bearer admin-tok"}
        assert client.post("/v1/embed", json={"texts": ["bad-json"]}, headers=h).status_code == 502
        assert client.post("/v1/embed", json={"texts": ["list-json"]}, headers=h).status_code == 502
        assert client.post("/v1/embed", json={"texts": ["400"]}, headers=h).status_code == 400
        assert client.post("/v1/embed", json={"texts": ["413"]}, headers=h).status_code == 413
        assert client.post("/v1/embed", json={"texts": ["500"]}, headers=h).status_code == 503
    asyncio.run(mock_http.aclose())

    def _conn_err(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused at http://svc-embed.internal:8082")

    mock_conn = httpx.AsyncClient(transport=httpx.MockTransport(_conn_err))
    conn_proxy = EmbedProxyClient(
        base_url="http://svc-embed.internal:8082", internal_token="tok", http_client=mock_conn
    )
    h_down = asyncio.run(conn_proxy.check_health())
    assert h_down.healthy is False
    assert h_down.error == "svc-embed unreachable"
    assert "svc-embed.internal" not in (h_down.error or "")
    assert "8082" not in (h_down.error or "")
    asyncio.run(mock_conn.aclose())


def test_embed_proxy_sanitizes_503_errors_trust_env_false_and_single_settings_fetch(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """L-API-2 + L-API-3: client 503 hides internal host/port/exception, owned httpx uses trust_env=False, single settings query."""
    import logging

    class _SettingsCountingStore(InMemoryApiIndexRepository):
        def __init__(self) -> None:
            super().__init__()
            self.settings_calls = 0

        async def get_server_settings(self):
            self.settings_calls += 1
            return await super().get_server_settings()

    store = _SettingsCountingStore()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")

    mode: dict[str, Any] = {"kind": "ok"}

    def _handler(request: httpx.Request) -> httpx.Response:
        if mode["kind"] == "connect":
            raise httpx.ConnectError("All connection attempts failed to http://10.42.0.99:8082/v1/embed")
        if mode["kind"] == "503":
            return httpx.Response(503, json={"error": "worker pool full on pod-embed-01:8082"})
        if mode["kind"] == "500":
            return httpx.Response(500, json={"error": "CUDA OOM on internal-node-7.corp:8082"})
        if mode["kind"] == "401":
            return httpx.Response(401, json={"error": "invalid internal token"})
        return httpx.Response(
            200,
            json={
                "model_id": "harrier-test",
                "embedding_dim": 4,
                "embeddings_b64": ["AAAAAAAAAAAAAAAAAAAAAA=="],
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    embed_proxy = EmbedProxyClient(
        base_url="http://10.42.0.99:8082",
        internal_token="super-secret-internal-token",
        http_client=mock_http,
    )
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        embed_proxy=embed_proxy,
        bootstrap_admin_token="admin-tok",
    )
    headers = {"Authorization": "Bearer admin-tok"}

    with caplog.at_level(logging.WARNING, logger="api_index.services.embed_proxy"), TestClient(app) as client:
        # L-API-3: POST /v1/embed fetches server_settings ONCE (shared between rate limit and enable_embeddings check)
        store.settings_calls = 0
        ok = client.post("/v1/embed", json={"texts": ["hello"]}, headers=headers)
        assert ok.status_code == 200
        assert store.settings_calls == 1

        # L-API-2: client-facing 503 responses never leak internal IP/host/port/upstream detail
        for err_kind in ("connect", "503", "500", "401"):
            mode["kind"] = err_kind
            resp = client.post("/v1/embed", json={"texts": ["hello"]}, headers=headers)
            assert resp.status_code == 503
            err_text = resp.json()["error"]
            assert err_text == "Embedding service is temporarily unavailable."
            assert "10.42.0.99" not in err_text
            assert "8082" not in err_text
            assert "pod-embed-01" not in err_text
            assert "internal-node-7" not in err_text
            assert "super-secret-internal-token" not in err_text

    assert any("Embedding service unreachable" in rec.message for rec in caplog.records)
    assert any("Embedding service returned HTTP 503" in rec.message for rec in caplog.records)
    assert any("Embedding service returned unexpected HTTP 500" in rec.message for rec in caplog.records)
    assert any("rejected internal authentication" in rec.message for rec in caplog.records)
    asyncio.run(mock_http.aclose())

    # L-API-2: Owned httpx.AsyncClient disables proxy env inheritance (trust_env=False)
    async def _check_owned_client() -> None:
        owned = EmbedProxyClient(base_url="http://svc-embed:8082", internal_token="tok")
        try:
            client_obj = owned._get_client()
            assert client_obj._trust_env is False
        finally:
            await owned.aclose()

    asyncio.run(_check_owned_client())
