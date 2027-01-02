"""Tests for the model-agnostic OpenAI-compatible HTTP embedding backend (INV-EMBED-OPENAI-COMPAT-CONTRACT)."""

from __future__ import annotations

import asyncio
import base64
import logging
import math
import struct
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import orjson
import pytest

from svc_embed import (
    DEFAULT_EMBED_BACKEND,
    DEFAULT_UPSTREAM_API_KEY_HEADER,
    DEFAULT_UPSTREAM_ENCODING_FORMAT,
    SERVICE_NAME,
    EmbeddingPoolError,
    EmbeddingPoolOverloadedError,
    OpenAICompatEmbedBackend,
    ReadyResponse,
    SvcEmbedSettings,
    build_svc_embed_app,
    create_openai_compat_backend_from_env,
    load_svc_embed_settings,
)
from svc_embed.services.openai_compat import _decode_and_normalize_vector, _parse_retry_after, _redact_secret


def _unpack_b64_f32(encoded: str) -> tuple[float, ...]:
    raw = base64.b64decode(encoded)
    assert len(raw) >= 4 and len(raw) % 4 == 0
    return struct.unpack(f"<{len(raw) // 4}f", raw)


def _pack_b64_f32(values: list[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}f", *values)).decode("ascii")


@pytest.mark.invariant
def test_openai_compat_backend_contract_security_and_asgi(caplog: pytest.LogCaptureFixture) -> None:
    """Verify INV-EMBED-OPENAI-COMPAT-CONTRACT: ASGI lifecycle, zero S3/model sync, normalization, redirect block, and key redaction."""
    secret_key = "sk-live-secret-token-998877"
    captured_requests: list[dict[str, Any]] = []
    mode = "ok"

    def _handler(request: httpx.Request) -> httpx.Response:
        body = orjson.loads(request.content)
        captured_requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": dict(request.headers),
                "body": body,
            }
        )
        if mode == "redirect":
            return httpx.Response(
                302,
                headers={"Location": "https://evil.example/steal-key"},
                content=b"redirecting",
            )
        if mode == "auth_echo":
            return httpx.Response(
                401,
                json={"error": {"message": f"Invalid key supplied: {secret_key}"}},
            )
        # Return out-of-order indices with unnormalized vectors and a dated model alias.
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "text-embedding-3-small-2024-05-01",
                "data": [
                    {"object": "embedding", "index": 1, "embedding": [0.0, 6.0, 8.0, 0.0]},
                    {"object": "embedding", "index": 0, "embedding": [3.0, 4.0, 0.0, 0.0]},
                ],
            },
        )

    env = {
        "EMBED_INTERNAL_TOKEN": "internal-svc-token",
        "EMBED_BACKEND": "OPENAI_COMPAT",
        "EMBED_UPSTREAM_URL": "https://embeddings.example.com/v1/embeddings",
        "EMBED_UPSTREAM_MODEL": "text-embedding-3-small",
        "EMBED_UPSTREAM_API_KEY": secret_key,
        "EMBED_UPSTREAM_MAX_CONCURRENCY": "3",
        "EMBED_QUERY_PREFIX": "query: ",
        "EMBED_DOC_PREFIX": "passage: ",
        "EMBED_MODEL_S3_PREFIX": "models/should-never-be-synced",
        "EIDOS_SEMANTIC_MODEL_DIR": "/nonexistent/models/path",
    }

    settings = load_svc_embed_settings(env)
    assert settings.backend == "openai_compat"
    assert settings.query_prefix == "query: "
    assert settings.doc_prefix == "passage: "
    assert settings.upstream_max_concurrency == 3
    assert secret_key not in repr(settings)
    assert secret_key not in str(settings)

    async def _run() -> None:
        nonlocal mode
        mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler), follow_redirects=True)
        try:
            with patch(
                "svc_embed.api.app.sync_model_cache_from_store",
                new=AsyncMock(side_effect=AssertionError("S3 model sync must never run for openai_compat")),
            ) as mock_sync:
                app = build_svc_embed_app(host_env=env, warm_on_startup=True)
                backend = app.state.pool
                assert isinstance(backend, OpenAICompatEmbedBackend)
                assert secret_key not in repr(backend)

                # Before lifespan start(), backend has 0 ready slots.
                assert backend.workers_ready == 0
                assert backend.is_ready is False

                # Attach mock transport for outbound upstream requests while keeping owned client lifecycle tested too.
                async with app.router.lifespan_context(app):
                    # S3 model sync must be completely bypassed.
                    mock_sync.assert_not_awaited()
                    assert app.state.model_sync_result.attempted is False
                    assert app.state.model_sync_result.succeeded is True

                    # Owned client was created on start() with follow_redirects=False.
                    assert backend._owned_client is not None
                    assert backend._owned_client.follow_redirects is False

                    # Inject MockTransport client (even with follow_redirects=True to verify per-request override).
                    owned_client_ref = backend._owned_client
                    backend._http_client = mock_client

                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://test"
                    ) as client:
                        # /healthz works unauthenticated.
                        hz = await client.get("/healthz")
                        assert hz.status_code == 200
                        assert hz.json()["service"] == SERVICE_NAME

                        # /readyz returns 200 immediately with backend="openai_compat" and embedding_dim=None before latch.
                        rz_before = await client.get("/readyz")
                        assert rz_before.status_code == 200
                        rb = rz_before.json()
                        assert rb["backend"] == "openai_compat"
                        assert rb["enabled"] is True
                        assert rb["ready"] is True
                        assert rb["workers_ready"] == 3
                        assert rb["workers_total"] == 3
                        assert rb["model_id"] == "text-embedding-3-small"
                        assert rb["embedding_dim"] is None
                        assert secret_key not in rz_before.text

                        # /v1/embed still fails closed without EMBED_INTERNAL_TOKEN.
                        assert (await client.post("/v1/embed", json={"texts": ["a"]})).status_code == 401

                        # Authenticated query embed: prefixes applied, indices sorted, L2 normalized, model_id stable.
                        auth_hdr = {"Authorization": "Bearer internal-svc-token"}
                        res_q = await client.post(
                            "/v1/embed",
                            headers=auth_hdr,
                            json={"texts": ["first", "second"], "is_query": True},
                        )
                        assert res_q.status_code == 200
                        body_q = res_q.json()
                        assert body_q["model_id"] == "text-embedding-3-small"
                        assert body_q["embedding_dim"] == 4
                        assert len(body_q["embeddings_b64"]) == 2
                        v0 = _unpack_b64_f32(body_q["embeddings_b64"][0])
                        v1 = _unpack_b64_f32(body_q["embeddings_b64"][1])
                        assert v0 == pytest.approx((0.6, 0.8, 0.0, 0.0), abs=1e-6)
                        assert v1 == pytest.approx((0.0, 0.6, 0.8, 0.0), abs=1e-6)
                        assert math.hypot(*v0) == pytest.approx(1.0, abs=1e-6)
                        assert math.hypot(*v1) == pytest.approx(1.0, abs=1e-6)

                        # Verify exact upstream request payload & headers.
                        req0 = captured_requests[-1]
                        assert req0["headers"]["authorization"] == f"Bearer {secret_key}"
                        assert req0["headers"]["accept-encoding"] == "identity"
                        assert req0["body"] == {
                            "model": "text-embedding-3-small",
                            "input": ["query: first", "query: second"],
                            "encoding_format": "float",
                        }

                        # After first call, embedding_dim is latched onto /readyz!
                        rz_after = await client.get("/readyz")
                        assert rz_after.status_code == 200
                        assert rz_after.json()["embedding_dim"] == 4

                        # Document embed uses doc_prefix with trailing space preserved.
                        res_d = await client.post(
                            "/v1/embed",
                            headers=auth_hdr,
                            json={"texts": ["doc a", "doc b"], "is_query": False},
                        )
                        assert res_d.status_code == 200
                        assert captured_requests[-1]["body"]["input"] == ["passage: doc a", "passage: doc b"]

                        # Redirect (302) must be rejected without following (even though mock_client has follow_redirects=True).
                        mode = "redirect"
                        count_before = len(captured_requests)
                        res_redir = await client.post("/v1/embed", headers=auth_hdr, json={"texts": ["redir"]})
                        assert res_redir.status_code == 503
                        assert len(captured_requests) == count_before + 1

                        # Upstream 401 echoing API key must redact secret everywhere (HTTP body, status, caplog).
                        mode = "auth_echo"
                        with caplog.at_level(logging.WARNING, logger="svc_embed.services.openai_compat"):
                            res_auth_err = await client.post(
                                "/v1/embed", headers=auth_hdr, json={"texts": ["secret-leak-check"]}
                            )
                        assert res_auth_err.status_code == 503
                        assert secret_key not in res_auth_err.text
                        assert secret_key not in (backend.status["last_error"] or "")
                        assert "[REDACTED]" in (backend.status["last_error"] or "")
                        for rec in caplog.records:
                            assert secret_key not in rec.getMessage()

                        # /metrics exposes counters and gauges cleanly.
                        metrics_text = (await client.get("/metrics")).text
                        assert 'svc_embed_requests_total{status="200"} 2' in metrics_text
                        assert "svc_embed_workers_ready 3" in metrics_text
                        assert "svc_embed_workers_total 3" in metrics_text
                        assert "svc_embed_model_sync_status 1\n" in metrics_text

                # Lifespan exit closes owned client and marks workers_ready=0.
                assert owned_client_ref.is_closed
                assert backend.workers_ready == 0
                assert backend.is_ready is False
        finally:
            await mock_client.aclose()

    asyncio.run(_run())


def test_settings_openai_compat_validation_and_env_loading() -> None:
    """Validate all new settings fields, defaults, URL/key/header security guards, and raw prefix preservation."""
    defaults = load_svc_embed_settings({})
    assert defaults.backend == DEFAULT_EMBED_BACKEND == "harrier"
    assert defaults.upstream_url is None
    assert defaults.upstream_model is None
    assert defaults.upstream_api_key == ""
    assert defaults.upstream_api_key_header == DEFAULT_UPSTREAM_API_KEY_HEADER == "Authorization"
    assert defaults.upstream_dimensions is None
    assert defaults.upstream_encoding_format == DEFAULT_UPSTREAM_ENCODING_FORMAT == "float"
    assert defaults.query_prefix == ""
    assert defaults.doc_prefix == ""
    assert defaults.upstream_max_concurrency == defaults.num_workers == 2

    # upstream_max_concurrency inherits num_workers both via env and direct model construction.
    assert SvcEmbedSettings(num_workers=5).upstream_max_concurrency == 5
    assert SvcEmbedSettings(num_workers=5, upstream_max_concurrency=9).upstream_max_concurrency == 9
    assert load_svc_embed_settings({"EMBED_WORKERS": "6"}).upstream_max_concurrency == 6
    assert (
        load_svc_embed_settings({"EMBED_WORKERS": "6", "EMBED_UPSTREAM_MAX_CONCURRENCY": "12"}).upstream_max_concurrency
        == 12
    )

    # ReadyResponse defaults backend="harrier" and accepts "openai_compat".
    r_def = ReadyResponse(
        status="ready", service=SERVICE_NAME, enabled=True, ready=True, workers_ready=1, workers_total=1, queue_depth=0
    )
    assert r_def.backend == "harrier"
    r_oai = ReadyResponse(
        status="ready",
        service=SERVICE_NAME,
        backend="openai_compat",
        enabled=True,
        ready=True,
        workers_ready=2,
        workers_total=2,
        queue_depth=0,
    )
    assert r_oai.backend == "openai_compat"

    # Case-insensitive backend & encoding_format, Azure query string URL, multiline prefix with trailing space.
    azure_env = {
        "EMBED_BACKEND": "  OpenAI_Compat ",
        "EMBED_UPSTREAM_URL": "https://res.openai.azure.com/openai/deployments/emb/embeddings?api-version=2024-02-01",
        "EMBED_UPSTREAM_MODEL": " text-embedding-3-large ",
        "EMBED_UPSTREAM_API_KEY": "az-key-!#$%&*+,-./09AZ_~",
        "EMBED_UPSTREAM_API_KEY_HEADER": "api-key",
        "EMBED_UPSTREAM_DIMENSIONS": "512",
        "EMBED_UPSTREAM_ENCODING_FORMAT": "BASE64",
        "EMBED_QUERY_PREFIX": "Instruct: Retrieve semantically similar text\nQuery: ",
        "EMBED_DOC_PREFIX": "passage: ",
    }
    az = load_svc_embed_settings(azure_env)
    assert az.backend == "openai_compat"
    assert az.upstream_url == azure_env["EMBED_UPSTREAM_URL"]
    assert az.upstream_model == "text-embedding-3-large"
    assert az.upstream_api_key == azure_env["EMBED_UPSTREAM_API_KEY"]
    assert az.upstream_api_key_header == "api-key"
    assert az.upstream_dimensions == 512
    assert az.upstream_encoding_format == "base64"
    assert az.query_prefix == "Instruct: Retrieve semantically similar text\nQuery: "
    assert az.doc_prefix == "passage: "
    assert azure_env["EMBED_UPSTREAM_API_KEY"] not in repr(az)

    # Local IPv6 and http:// URLs allowed; encoding_format="none" allowed; disabled openai_compat needs no URL/model.
    local_cfg = load_svc_embed_settings(
        {
            "EMBED_BACKEND": "openai_compat",
            "EMBED_UPSTREAM_URL": "http://[::1]:11434/v1/embeddings",
            "EMBED_UPSTREAM_MODEL": "nomic-embed-text",
            "EMBED_UPSTREAM_ENCODING_FORMAT": "NONE",
            "EMBED_UPSTREAM_API_KEY": "",
            "EMBED_UPSTREAM_API_KEY_HEADER": "",
        }
    )
    assert local_cfg.upstream_api_key == ""
    assert local_cfg.upstream_api_key_header == "Authorization"
    assert local_cfg.upstream_encoding_format == "none"

    disabled_oai = load_svc_embed_settings({"EMBED_BACKEND": "openai_compat", "EMBED_ENABLED": "false"})
    assert disabled_oai.enabled is False
    assert disabled_oai.backend == "openai_compat"
    assert disabled_oai.upstream_url is None
    assert disabled_oai.upstream_model is None

    # Unknown backend fails fast.
    with pytest.raises(ValueError, match="EMBED_BACKEND"):
        load_svc_embed_settings({"EMBED_BACKEND": "bedrock"})
    with pytest.raises(ValueError, match="EMBED_BACKEND"):
        SvcEmbedSettings(backend=123)  # type: ignore[arg-type]

    # Missing required URL or model when openai_compat + enabled=True.
    with pytest.raises(ValueError, match="EMBED_UPSTREAM_URL"):
        load_svc_embed_settings({"EMBED_BACKEND": "openai_compat", "EMBED_UPSTREAM_MODEL": "m"})
    with pytest.raises(ValueError, match="EMBED_UPSTREAM_MODEL"):
        load_svc_embed_settings(
            {"EMBED_BACKEND": "openai_compat", "EMBED_UPSTREAM_URL": "https://api.openai.com/v1/embeddings"}
        )
    with pytest.raises(ValueError, match="EMBED_UPSTREAM_MODEL"):
        load_svc_embed_settings(
            {
                "EMBED_BACKEND": "openai_compat",
                "EMBED_UPSTREAM_URL": "https://api.openai.com/v1/embeddings",
                "EMBED_UPSTREAM_MODEL": "   ",
            }
        )
    with pytest.raises(ValueError, match="EMBED_UPSTREAM_MODEL"):
        load_svc_embed_settings(
            {
                "EMBED_BACKEND": "openai_compat",
                "EMBED_UPSTREAM_URL": "https://api.openai.com/v1/embeddings",
                "EMBED_UPSTREAM_MODEL": "bad\nmodel",
            }
        )

    # Hostile URL rejections: schemes, missing host, invalid port, control chars, whitespace, fragment, backslash, creds.
    bad_urls = [
        "file:///etc/passwd",
        "ftp://example.com/v1/embeddings",
        "javascript:alert(1)",
        "/v1/embeddings",
        "https://",
        "https://:8080/v1/embeddings",
        "https://example.com:0/v1/embeddings",
        "https://example.com:99999/v1/embeddings",
        "https://example.com:notaport/v1/embeddings",
        "https://user:pass@api.openai.com/v1/embeddings",
        "https://user@api.openai.com/v1/embeddings",
        "https://@api.openai.com/v1/embeddings",
        "https://api.openai.com/v1/embeddings#frag",
        "https://api.openai.com/v1/embeddings#",
        "https://api.openai.com\\v1/embeddings",
        "https://api.openai.com/v1/embed dings",
        " https://api.openai.com/v1/embeddings ",
        "https://api.openai.com/v1/embeddings\n",
        "https://api.openai.com/v1/embeddings\r\nX-Evil: 1",
        "https://api.openai.com/v1/embeddings\x00",
        "https://api.openai.com/v1/embeddings\x7f",
        "https://api.openai.com/v1/embeddings\x85",
    ]
    for bad_url in bad_urls:
        with pytest.raises(ValueError, match="EMBED_UPSTREAM_URL"):
            load_svc_embed_settings(
                {
                    "EMBED_BACKEND": "openai_compat",
                    "EMBED_UPSTREAM_URL": bad_url,
                    "EMBED_UPSTREAM_MODEL": "m",
                }
            )

    # API key printable ASCII 0x21..0x7E validation (and never echoes secret in exception!).
    for bad_key in ("sk bad", "sk\nsecret", "sk\r\nX-Inject: 1", "sk\tsecret", "sk-nonascii-é", "   "):
        with pytest.raises(ValueError, match="EMBED_UPSTREAM_API_KEY") as exc_info:
            load_svc_embed_settings({"EMBED_UPSTREAM_API_KEY": bad_key})
        if bad_key.strip():
            assert bad_key.strip() not in str(exc_info.value)
        with pytest.raises(ValueError, match="EMBED_UPSTREAM_API_KEY") as direct_exc:
            SvcEmbedSettings(upstream_api_key=bad_key)
        if bad_key.strip():
            assert bad_key.strip() not in str(direct_exc.value)

    # API key header token validation & forbidden framing header rejection.
    for bad_header in ("Bad Header", "X-Key: 1", "X-Key\r\nEvil: 1", "Host", "Content-Length", "Content-Type"):
        with pytest.raises(ValueError, match="EMBED_UPSTREAM_API_KEY_HEADER"):
            load_svc_embed_settings({"EMBED_UPSTREAM_API_KEY_HEADER": bad_header})

    # Dimensions, encoding_format, and max_concurrency validation.
    for bad_dim in ("0", "-5", "abc"):
        with pytest.raises(ValueError, match="EMBED_UPSTREAM_DIMENSIONS"):
            load_svc_embed_settings({"EMBED_UPSTREAM_DIMENSIONS": bad_dim})
    with pytest.raises(ValueError):
        SvcEmbedSettings(upstream_dimensions=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        SvcEmbedSettings(upstream_max_concurrency=True)  # type: ignore[arg-type]
    for bad_mc in ("0", "-2", "nope"):
        with pytest.raises(ValueError, match="EMBED_UPSTREAM_MAX_CONCURRENCY"):
            load_svc_embed_settings({"EMBED_UPSTREAM_MAX_CONCURRENCY": bad_mc})
    with pytest.raises(ValueError, match="EMBED_UPSTREAM_ENCODING_FORMAT"):
        load_svc_embed_settings({"EMBED_UPSTREAM_ENCODING_FORMAT": "int8"})
    with pytest.raises(ValueError, match="EMBED_UPSTREAM_ENCODING_FORMAT"):
        SvcEmbedSettings(upstream_encoding_format=123)  # type: ignore[arg-type]


def test_openai_compat_request_formats_azure_ollama_base64_and_prefixes() -> None:
    """Verify Azure custom header + query string, unauthenticated local Ollama, base64/none formats, dimensions, and edge vectors."""

    async def _run() -> None:
        # 1. Azure OpenAI: custom header (raw key, no Bearer), query string preserved, dimensions sent & pre-populated.
        seen_azure: list[httpx.Request] = []

        def _azure_handler(request: httpx.Request) -> httpx.Response:
            seen_azure.append(request)
            return httpx.Response(
                200,
                json={
                    "model": "text-embedding-3-small",
                    "data": [{"index": 0, "embedding": _pack_b64_f32([0.0, 3.0, 4.0, 0.0])}],
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(_azure_handler)) as client:
            az_backend = OpenAICompatEmbedBackend(
                upstream_url="https://my-res.openai.azure.com/openai/deployments/emb/embeddings?api-version=2024-02-01",
                upstream_model="text-embedding-3-small",
                upstream_api_key="azure-raw-secret",
                upstream_api_key_header="api-key",
                upstream_dimensions=4,
                upstream_encoding_format="base64",
                http_client=client,
            )
            # embedding_dim is immediately known before first call!
            assert az_backend.embedding_dim == 4
            assert az_backend.status["embedding_dim"] == 4
            res = await az_backend.embed(["azure doc"], is_query=False)
            assert res["embedding_dim"] == 4
            assert _unpack_b64_f32(res["embeddings_b64"][0]) == pytest.approx((0.0, 0.6, 0.8, 0.0), abs=1e-6)
            req = seen_azure[0]
            assert str(req.url) == (
                "https://my-res.openai.azure.com/openai/deployments/emb/embeddings?api-version=2024-02-01"
            )
            assert req.headers["api-key"] == "azure-raw-secret"
            assert "authorization" not in req.headers
            assert orjson.loads(req.content) == {
                "model": "text-embedding-3-small",
                "input": ["azure doc"],
                "encoding_format": "base64",
                "dimensions": 4,
            }
            await az_backend.aclose()

        # 2. Local unauthenticated Ollama + encoding_format="none" + case-insensitive authorization + extreme/zero vectors.
        seen_local: list[httpx.Request] = []

        def _local_handler(request: httpx.Request) -> httpx.Response:
            seen_local.append(request)
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 0, "embedding": [0.0, 0.0]},
                        {"index": 1, "embedding": [1e200, 1e200]},
                    ]
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(_local_handler)) as client:
            local_backend = create_openai_compat_backend_from_env(
                {
                    "EMBED_BACKEND": "openai_compat",
                    "EMBED_UPSTREAM_URL": "http://ollama:11434/v1/embeddings",
                    "EMBED_UPSTREAM_MODEL": "nomic-embed-text",
                    "EMBED_UPSTREAM_ENCODING_FORMAT": "none",
                    "EMBED_QUERY_PREFIX": "search_query: ",
                    "EMBED_DOC_PREFIX": "search_document: ",
                },
                http_client=client,
            )
            res_local = await local_backend.embed(["zero", "huge"], is_query=True)
            assert res_local["model_id"] == "nomic-embed-text"
            assert res_local["embedding_dim"] == 2
            assert _unpack_b64_f32(res_local["embeddings_b64"][0]) == pytest.approx((0.0, 0.0), abs=1e-6)
            expected_unit = 1.0 / math.sqrt(2.0)
            assert _unpack_b64_f32(res_local["embeddings_b64"][1]) == pytest.approx(
                (expected_unit, expected_unit), abs=1e-6
            )
            req_local = seen_local[0]
            assert "authorization" not in req_local.headers
            body_local = orjson.loads(req_local.content)
            assert "encoding_format" not in body_local
            assert "dimensions" not in body_local
            assert body_local["input"] == ["search_query: zero", "search_query: huge"]
            await local_backend.stop()

        # 3. Case-insensitive lowercase "authorization" header still formats as "Bearer <key>".
        seen_auth: list[httpx.Request] = []

        def _auth_handler(request: httpx.Request) -> httpx.Response:
            seen_auth.append(request)
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_auth_handler)) as client:
            b_auth = OpenAICompatEmbedBackend(
                upstream_url="https://proxy.example/v1/embeddings",
                upstream_model="m",
                upstream_api_key="tok-abc",
                upstream_api_key_header="authorization",
                http_client=client,
            )
            await b_auth.embed(["hi"])
            assert seen_auth[0].headers["authorization"] == "Bearer tok-abc"
            await b_auth.aclose()

    asyncio.run(_run())


def test_openai_compat_response_validation_and_error_mapping() -> None:
    """Cover upstream HTTP status mapping, timeouts, network errors, size caps, and hostile JSON/vector validation."""
    assert _parse_retry_after(None) == 1
    assert _parse_retry_after("0") == 1
    assert _parse_retry_after("abc") == 1
    assert _parse_retry_after("7") == 7
    assert _parse_retry_after("9999") == 60
    assert _redact_secret("err with sk+a/b and sk%2Ba%2Fb", "sk+a/b") == "err with [REDACTED] and [REDACTED]"
    assert _redact_secret("no secret", "") == "no secret"

    # Direct float-list non-finite & int overflow rejection in _decode_and_normalize_vector.
    for bad_vec in ([float("nan"), 1.0], [float("inf"), 1.0], [float("-inf"), 1.0], [10**400, 1.0]):
        with pytest.raises(EmbeddingPoolError) as exc_nf:
            _decode_and_normalize_vector(bad_vec, index=0)
        assert exc_nf.value.status_code == 503

    async def _run() -> None:
        secret = "sk-error-secret-42"

        async def _call_with_response(
            response: httpx.Response | Exception,
            *,
            max_response_bytes: int = 1024 * 1024,
            upstream_dimensions: int | None = None,
            timeout_seconds: float = 5.0,
            texts: list[str] | None = None,
        ) -> EmbeddingPoolError:
            def _handler(_request: httpx.Request) -> httpx.Response:
                if isinstance(response, Exception):
                    raise response
                return response

            async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
                backend = OpenAICompatEmbedBackend(
                    upstream_url="https://api.example/v1/embeddings",
                    upstream_model="m",
                    upstream_api_key=secret,
                    upstream_dimensions=upstream_dimensions,
                    max_response_bytes=max_response_bytes,
                    request_timeout_seconds=timeout_seconds,
                    http_client=client,
                )
                try:
                    with pytest.raises(EmbeddingPoolError) as exc_info:
                        await backend.embed(texts or ["hello"])
                    err = exc_info.value
                    assert secret not in str(err)
                    assert secret not in err.public_message
                    assert secret not in (backend.status["last_error"] or "")
                    return err
                finally:
                    await backend.aclose()

        # Status mappings: 429, 503, 504, 502, 500, 401, 403, 400, 404, 307 redirect.
        err_429 = await _call_with_response(
            httpx.Response(429, headers={"Retry-After": "9"}, content=f"rate limit {secret}".encode())
        )
        assert isinstance(err_429, EmbeddingPoolOverloadedError)
        assert err_429.status_code == 503
        assert err_429.retry_after == 9

        err_503 = await _call_with_response(httpx.Response(503, content=b"overloaded"))
        assert isinstance(err_503, EmbeddingPoolOverloadedError)
        assert err_503.status_code == 503
        assert err_503.retry_after == 1

        assert (await _call_with_response(httpx.Response(504, content=b"gateway timeout"))).status_code == 504
        assert (await _call_with_response(httpx.Response(502, content=b"bad gateway"))).status_code == 503
        assert (await _call_with_response(httpx.Response(500, content=b"server err"))).status_code == 503
        assert (await _call_with_response(httpx.Response(403, content=b"forbidden"))).status_code == 503
        assert (await _call_with_response(httpx.Response(400, content=b"bad model"))).status_code == 503
        assert (
            await _call_with_response(httpx.Response(307, headers={"Location": "https://other"}))
        ).status_code == 503

        # Timeout & network exceptions.
        assert (await _call_with_response(httpx.ReadTimeout(f"timeout {secret}"))).status_code == 504
        assert (await _call_with_response(httpx.ConnectError(f"refused {secret}"))).status_code == 503

        # Slow-loris streaming body hits asyncio.timeout -> 504.
        class _SlowStream(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                yield b'{"data":'
                await asyncio.sleep(1.0)
                yield b"[]}"

        err_slow = await _call_with_response(httpx.Response(200, stream=_SlowStream()), timeout_seconds=0.1)
        assert err_slow.status_code == 504

        # Oversized response rejected via Content-Length header AND via streaming chunk cap without Content-Length.
        err_cl_cap = await _call_with_response(
            httpx.Response(200, headers={"Content-Length": "99999"}, content=b"{}"),
            max_response_bytes=128,
        )
        assert err_cl_cap.status_code == 503

        class _ChunkedHugeStream(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                for _ in range(10):
                    yield b"x" * 64

        err_stream_cap = await _call_with_response(
            httpx.Response(200, stream=_ChunkedHugeStream()),
            max_response_bytes=128,
        )
        assert err_stream_cap.status_code == 503

        # Oversized error body is capped cleanly without OOM.
        class _HugeErrorStream(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                for _ in range(20):
                    yield b"E" * 1024

        err_huge_err = await _call_with_response(httpx.Response(500, stream=_HugeErrorStream()))
        assert err_huge_err.status_code == 503

        # Hostile JSON & vector payloads.
        nan_b64 = base64.b64encode(struct.pack("<2f", float("nan"), 1.0)).decode("ascii")
        inf_b64 = base64.b64encode(struct.pack("<2f", float("inf"), 1.0)).decode("ascii")
        bad_payloads: list[tuple[bytes, list[str], int | None]] = [
            (b"{not-json", ["a"], None),
            (b"[]", ["a"], None),
            (orjson.dumps({"data": []}), ["a"], None),
            (orjson.dumps({"data": ["not-an-object"]}), ["a"], None),
            (orjson.dumps({"data": [{"index": True, "embedding": [1.0]}]}), ["a"], None),
            (orjson.dumps({"data": [{"index": 2, "embedding": [1.0]}]}), ["a"], None),
            (
                orjson.dumps({"data": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [1.0]}]}),
                ["a", "b"],
                None,
            ),
            (orjson.dumps({"data": [{"index": 0, "embedding": []}]}), ["a"], None),
            (orjson.dumps({"data": [{"index": 0, "embedding": [True, 1.0]}]}), ["a"], None),
            (orjson.dumps({"data": [{"index": 0, "embedding": ["1.0"]}]}), ["a"], None),
            (orjson.dumps({"data": [{"index": 0, "embedding": ""}]}), ["a"], None),
            (orjson.dumps({"data": [{"index": 0, "embedding": "!!!not-base64!!!"}]}), ["a"], None),
            (
                orjson.dumps({"data": [{"index": 0, "embedding": base64.b64encode(b"123").decode("ascii")}]}),
                ["a"],
                None,
            ),
            (orjson.dumps({"data": [{"index": 0, "embedding": nan_b64}]}), ["a"], None),
            (orjson.dumps({"data": [{"index": 0, "embedding": inf_b64}]}), ["a"], None),
            (orjson.dumps({"data": [{"index": 0, "embedding": 12345}]}), ["a"], None),
            (
                orjson.dumps({"data": [{"index": 0, "embedding": [1.0, 2.0]}, {"index": 1, "embedding": [1.0]}]}),
                ["a", "b"],
                None,
            ),
            (orjson.dumps({"data": [{"index": 0, "embedding": [1.0, 2.0, 3.0]}]}), ["a"], 4),
        ]
        for raw_body, texts, req_dim in bad_payloads:
            err = await _call_with_response(
                httpx.Response(200, content=raw_body),
                texts=texts,
                upstream_dimensions=req_dim,
            )
            assert err.status_code == 503

        # Dimension drift after latching on first successful call -> rejected with 503!
        call_num = 0

        def _drift_handler(_request: httpx.Request) -> httpx.Response:
            nonlocal call_num
            call_num += 1
            vec = [1.0, 0.0] if call_num == 1 else [1.0, 0.0, 0.0]
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": vec}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_drift_handler)) as client:
            b_drift = OpenAICompatEmbedBackend(
                upstream_url="https://api.example/v1/embeddings",
                upstream_model="m",
                http_client=client,
            )
            first = await b_drift.embed(["first"])
            assert first["embedding_dim"] == 2
            assert b_drift.embedding_dim == 2
            with pytest.raises(EmbeddingPoolError) as exc_drift:
                await b_drift.embed(["second"])
            assert exc_drift.value.status_code == 503
            await b_drift.aclose()

    asyncio.run(_run())


def test_openai_compat_concurrency_backpressure_shutdown_and_disabled(tmp_path: Path) -> None:
    """Verify concurrency parallelism, bounded queue 503+Retry-After, waiter timeout/cancel, shutdown, and disabled mode."""
    # Constructor bounds validation.
    with pytest.raises(ValueError, match="max_concurrency"):
        OpenAICompatEmbedBackend(upstream_url="https://a.test/v1", upstream_model="m", max_concurrency=0)
    with pytest.raises(ValueError, match="max_queue_depth"):
        OpenAICompatEmbedBackend(upstream_url="https://a.test/v1", upstream_model="m", max_queue_depth=-1)
    with pytest.raises(ValueError, match="max_batch_size"):
        OpenAICompatEmbedBackend(upstream_url="https://a.test/v1", upstream_model="m", max_batch_size=0)
    with pytest.raises(ValueError, match="max_text_chars"):
        OpenAICompatEmbedBackend(upstream_url="https://a.test/v1", upstream_model="m", max_text_chars=0)
    with pytest.raises(ValueError, match="request_timeout_seconds"):
        OpenAICompatEmbedBackend(upstream_url="https://a.test/v1", upstream_model="m", request_timeout_seconds=0)
    with pytest.raises(ValueError, match="max_response_bytes"):
        OpenAICompatEmbedBackend(upstream_url="https://a.test/v1", upstream_model="m", max_response_bytes=0)
    with pytest.raises(ValueError, match="upstream_dimensions"):
        OpenAICompatEmbedBackend(upstream_url="https://a.test/v1", upstream_model="m", upstream_dimensions=0)
    with pytest.raises(ValueError, match="upstream_url"):
        OpenAICompatEmbedBackend(enabled=True, upstream_url=None, upstream_model="m")
    with pytest.raises(ValueError, match="upstream_model"):
        OpenAICompatEmbedBackend(enabled=True, upstream_url="https://a.test/v1", upstream_model=None)

    async def _run() -> None:
        # 1. Parallel execution across max_concurrency=2 slots.
        async def _slow_handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.2)
            body = orjson.loads(request.content)
            return httpx.Response(
                200,
                json={"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(body["input"]))]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(_slow_handler)) as client:
            b_par = OpenAICompatEmbedBackend(
                upstream_url="https://api.example/v1/embeddings",
                upstream_model="m",
                max_concurrency=2,
                max_queue_depth=4,
                http_client=client,
            )
            assert await b_par.start() == 2
            t0 = time.monotonic()
            r1, r2 = await asyncio.gather(b_par.embed(["a"]), b_par.embed(["b"]))
            elapsed = time.monotonic() - t0
            assert r1["embedding_dim"] == 2 and r2["embedding_dim"] == 2
            assert elapsed < 0.38, f"Expected parallel execution (<0.38s), took {elapsed:.3f}s"
            await b_par.aclose()

        # 2. Bounded queue backpressure (max_concurrency=1, max_queue_depth=1) -> 3rd gets 503 + Retry-After: 1!
        gate = asyncio.Event()

        async def _gated_handler(_request: httpx.Request) -> httpx.Response:
            await gate.wait()
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 0.0]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_gated_handler)) as client:
            b_queue = OpenAICompatEmbedBackend(
                upstream_url="https://api.example/v1/embeddings",
                upstream_model="m",
                max_concurrency=1,
                max_queue_depth=1,
                request_timeout_seconds=5.0,
                http_client=client,
            )
            token = "queue-tok"
            app_q = build_svc_embed_app(pool=b_queue, internal_token=token, warm_on_startup=False)
            assert await b_queue.start() == 1
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_q), base_url="http://test") as asgi:
                hdr = {"Authorization": f"Bearer {token}"}
                t1 = asyncio.create_task(asgi.post("/v1/embed", headers=hdr, json={"texts": ["1"]}))
                await asyncio.sleep(0.03)
                t2 = asyncio.create_task(asgi.post("/v1/embed", headers=hdr, json={"texts": ["2"]}))
                await asyncio.sleep(0.03)
                assert b_queue.queue_depth == 1

                # Third concurrent request fails fast with 503 + Retry-After: 1.
                r3 = await asgi.post("/v1/embed", headers=hdr, json={"texts": ["3"]})
                assert r3.status_code == 503
                assert r3.headers.get("retry-after") == "1"

                gate.set()
                resp1, resp2 = await asyncio.gather(t1, t2)
                assert resp1.status_code == 200
                assert resp2.status_code == 200
                assert "svc_embed_queue_rejected_total 1" in (await asgi.get("/metrics")).text
            await b_queue.aclose()

        # 3. Queue waiter timeout -> 504, waiter cancellation, and aclose() rejecting queued waiters with 503.
        gate_to = asyncio.Event()

        async def _hold_handler(_request: httpx.Request) -> httpx.Response:
            await gate_to.wait()
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_hold_handler)) as client:
            b_to = OpenAICompatEmbedBackend(
                upstream_url="https://api.example/v1/embeddings",
                upstream_model="m",
                max_concurrency=1,
                max_queue_depth=3,
                request_timeout_seconds=0.15,
                http_client=client,
            )
            assert await b_to.start() == 1
            active = asyncio.create_task(b_to.embed(["active"]))
            await asyncio.sleep(0.02)

            # Cancelled waiter releases cleanly.
            t_cancel = asyncio.create_task(b_to.embed(["cancel-me"]))
            await asyncio.sleep(0.02)
            assert b_to.queue_depth == 1
            t_cancel.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t_cancel
            assert b_to.queue_depth == 0

            # Timed-out waiter raises 504.
            with pytest.raises(EmbeddingPoolError) as exc_wait_to:
                await b_to.embed(["wait-timeout"])
            assert exc_wait_to.value.status_code == 504

            # Active also times out cleanly.
            with pytest.raises(EmbeddingPoolError) as exc_act_to:
                await active
            assert exc_act_to.value.status_code == 504
            await b_to.aclose()

            # Closed backend rejects new embed calls with 503.
            with pytest.raises(EmbeddingPoolError) as exc_closed:
                await b_to.embed(["after-close"])
            assert exc_closed.value.status_code == 503

        # 4. aclose() wakes pending queued waiters with 503.
        gate_close = asyncio.Event()

        async def _close_handler(_request: httpx.Request) -> httpx.Response:
            await gate_close.wait()
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_close_handler)) as client:
            b_close = OpenAICompatEmbedBackend(
                upstream_url="https://api.example/v1/embeddings",
                upstream_model="m",
                max_concurrency=1,
                max_queue_depth=2,
                request_timeout_seconds=5.0,
                http_client=client,
            )
            assert await b_close.start() == 1
            t_run = asyncio.create_task(b_close.embed(["run"]))
            await asyncio.sleep(0.02)
            t_wait = asyncio.create_task(b_close.embed(["wait"]))
            await asyncio.sleep(0.02)
            assert b_close.queue_depth == 1
            await b_close.aclose()
            with pytest.raises(EmbeddingPoolError) as exc_w:
                await t_wait
            assert exc_w.value.status_code == 503
            gate_close.set()
            await t_run

        # 5. Disabled mode (EMBED_ENABLED=false, EMBED_BACKEND=openai_compat, zero upstream URL/model).
        app_disabled = build_svc_embed_app(
            host_env={
                "EMBED_INTERNAL_TOKEN": "dis-tok",
                "EMBED_BACKEND": "openai_compat",
                "EMBED_ENABLED": "false",
                "EIDOS_SEMANTIC_MODEL_DIR": str(tmp_path / "does-not-exist"),
            },
            warm_on_startup=True,
        )
        async with (
            app_disabled.router.lifespan_context(app_disabled),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_disabled), base_url="http://test") as client,
        ):
            rz = await client.get("/readyz")
            assert rz.status_code == 200
            body = rz.json()
            assert body["backend"] == "openai_compat"
            assert body["enabled"] is False
            assert body["ready"] is True
            assert body["workers_ready"] == 0
            assert body["model_id"] is None
            assert body["embedding_dim"] is None

            emb = await client.post(
                "/v1/embed",
                headers={"Authorization": "Bearer dis-tok"},
                json={"texts": ["hello"]},
            )
            assert emb.status_code == 503

        # 6. Direct validate_inputs checks & total_restarts / trigger_recovery parity.
        b_val = OpenAICompatEmbedBackend(enabled=False)
        assert b_val.total_restarts == 0
        assert b_val.trigger_recovery() == 0
        assert await b_val.start() == 0
        with pytest.raises(EmbeddingPoolError) as e_bool:
            b_val.validate_inputs(["a"], is_query="yes")  # type: ignore[arg-type]
        assert e_bool.value.status_code == 400
        with pytest.raises(EmbeddingPoolError):
            b_val.validate_inputs([], is_query=False)
        with pytest.raises(EmbeddingPoolError):
            b_val.validate_inputs("scalar", is_query=False)
        with pytest.raises(EmbeddingPoolError):
            b_val.validate_inputs(["a"] * 17, is_query=False)
        with pytest.raises(EmbeddingPoolError):
            b_val.validate_inputs([123], is_query=False)  # type: ignore[list-item]
        with pytest.raises(EmbeddingPoolError):
            b_val.validate_inputs(["x" * 16_385], is_query=False)
        await b_val.aclose()

    asyncio.run(_run())
