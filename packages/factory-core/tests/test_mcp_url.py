"""Tests for HTTP-only MCP URL SSRF validation (INV-MCP-URL-SSRF-GUARD)."""

from __future__ import annotations

import pytest

from factory_core.contracts import validate_mcp_url


def test_validate_mcp_url_ssrf_guard() -> None:
    """Verify INV-MCP-URL-SSRF-GUARD: HTTP-only transports, https external, opt-in internal http, metadata/loopback blocked."""
    # Valid external https:// URLs
    assert (
        validate_mcp_url("https://mcp.example.com/v1/mcp/", transport="streamable_http")
        == "https://mcp.example.com/v1/mcp"
    )
    assert validate_mcp_url("https://sse.example.com/events", transport="sse") == "https://sse.example.com/events"

    # Valid cluster-internal http:// ONLY when allow_private_host=True
    for internal_url in (
        "http://10.0.1.5:8080/mcp",
        "http://192.168.10.2:9000/sse",
        "http://mcp-github.default.svc.cluster.local:8080/mcp",
        "http://mcp-github.eidos.svc/mcp",
        "http://index-service:8081/mcp",
        "http://tools.internal/mcp",
    ):
        with pytest.raises(ValueError):
            validate_mcp_url(internal_url, transport="streamable_http", allow_private_host=False)
        assert validate_mcp_url(internal_url, transport="streamable_http", allow_private_host=True) == internal_url

    # Non-HTTP transports (including stdio) must always be rejected
    for bad_transport in ("stdio", "ws", "grpc", ""):
        with pytest.raises(ValueError, match="Unsupported MCP transport"):
            validate_mcp_url("https://mcp.example.com/mcp", transport=bad_transport)

    # External plain http:// rejected even with allow_private_host=True (including transition IPv6 embedding public IPv4)
    for public_http in (
        "http://mcp.example.com/mcp",
        "http://8.8.8.8/mcp",
        "http://1.1.1.1:8080/sse",
        "http://[2002:0808:0808::1]/mcp",
        "http://[2001:0000:0101:0101:0000:0000:fefe:fefe]/mcp",
        "http://[64:ff9b:1::1.1.1.1]/mcp",
    ):
        with pytest.raises(ValueError, match="private or cluster-internal"):
            validate_mcp_url(public_http, transport="streamable_http", allow_private_host=True)

    # Cloud metadata, link-local, non-canonical IPv4, IPv4-mapped IPv6, unspecified, credentials, query, fragment, whitespace
    blocked_urls = [
        "http://169.254.169.254/latest/meta-data",
        "https://169.254.169.254/latest/meta-data",
        "http://169.254.0.1/mcp",
        "http://100.100.100.200/latest",
        "http://2852039166/latest",  # decimal 169.254.169.254
        "http://0xa9fea9fe/latest",  # hex 169.254.169.254
        "http://0251.0376.0251.0376/latest",  # octal 169.254.169.254
        "http://[::ffff:169.254.169.254]/latest",
        "https://[fd00:ec2::254]/latest/meta-data",
        "http://[fd00:ec2::254]/latest/meta-data",
        "http://0.0.0.1/mcp",
        "https://0.1.2.3/mcp",
        "http://[::ffff:0.1.2.3]/mcp",
        "https://[::169.254.169.254]/latest",
        "https://[64:ff9b::169.254.169.254]/latest",
        "https://[64:ff9b::a9fe:a9fe]/latest",
        "https://[2002:a9fe:a9fe::1]/latest",
        "http://metadata.ec2.internal/latest",
        "https://instance-data.ec2.internal/latest",
        "https://mcp.example.com/mcp?",
        "https://mcp.example.com/mcp#",
        "http://[fe80::1]/mcp",
        "http://metadata.google.internal/computeMetadata/v1",
        "https://metadata.google.internal./computeMetadata/v1",
        "http://metadata.azure.com/metadata/instance",
        "http://0.0.0.0:8080/mcp",
        "http://[::]/mcp",
        "http://127.0.0.1:8080/mcp",
        "http://localhost:8080/mcp",
        "http://sub.localhost:8080/mcp",
        "http://[::1]:8080/mcp",
        "https://user:pass@mcp.example.com/mcp",
        "https://mcp.example.com/mcp?api_key=secret",
        "https://mcp.example.com/mcp#frag",
        " https://mcp.example.com/mcp",
        "https://mcp.example.com/mcp\n",
        "https://mcp.example.com\\evil",
        "file:///etc/passwd",
        "ftp://mcp.example.com/mcp",
    ]
    for bad_url in blocked_urls:
        with pytest.raises(ValueError):
            validate_mcp_url(bad_url, transport="streamable_http", allow_private_host=True, allow_loopback=False)

    # Loopback allowed only when internal caller explicitly passes allow_loopback=True
    assert (
        validate_mcp_url(
            "http://127.0.0.1:9000/mcp", transport="streamable_http", allow_private_host=True, allow_loopback=True
        )
        == "http://127.0.0.1:9000/mcp"
    )
    assert (
        validate_mcp_url("http://localhost:9000/sse", transport="sse", allow_private_host=True, allow_loopback=True)
        == "http://localhost:9000/sse"
    )
    # Metadata remains blocked even with allow_loopback=True
    with pytest.raises(ValueError):
        validate_mcp_url(
            "http://169.254.169.254/latest", transport="streamable_http", allow_private_host=True, allow_loopback=True
        )
    # Non-canonical 2/3-part IPv4, non-string transport/url, invalid port, empty host, non-ASCII
    from typing import Any, cast

    for bad_val, tr in (
        (123, "streamable_http"),
        ("https://mcp.example.com/mcp", 123),
        ("https://169.16689662/mcp", "sse"),
        ("https://169.254.43518/mcp", "sse"),
        ("https://mcp.example.com:99999/mcp", "sse"),
        ("https:///mcp", "sse"),
        ("https://mçp.example.com/mcp", "sse"),
    ):
        with pytest.raises(ValueError):
            validate_mcp_url(cast(Any, bad_val), transport=cast(Any, tr))
