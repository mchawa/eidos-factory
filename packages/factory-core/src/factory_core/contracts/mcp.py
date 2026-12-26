"""HTTP-only MCP server types and fail-closed SSRF URL validator (stdlib-only)."""

from __future__ import annotations

import ipaddress
import re
from typing import Literal
from urllib.parse import urlsplit

McpTransport = Literal["streamable_http", "sse"]
McpRiskLevel = Literal["read_only", "mutating", "external"]
VALID_MCP_TRANSPORTS: frozenset[str] = frozenset({"streamable_http", "sse"})
VALID_MCP_RISK_LEVELS: frozenset[str] = frozenset({"read_only", "mutating", "external"})

_METADATA_HOSTS: frozenset[str] = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "metadata.azure.com",
        "metadata.ec2.internal",
        "instance-data",
        "instance-data.ec2.internal",
    }
)
_METADATA_IPS: frozenset[str] = frozenset({"100.100.100.200", "168.63.129.16"})
_IPV4_THIS_NETWORK = ipaddress.IPv4Network("0.0.0.0/8")
_IPV4_CGNAT = ipaddress.IPv4Network("100.64.0.0/10")
_IPV6_DEPRECATED_SITE_LOCAL = ipaddress.IPv6Network("fec0::/10")
_IMDSV2_IPV6_NETWORK = ipaddress.IPv6Network("fd00:ec2::/64")
_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.IPv6Network("64:ff9b:1::/48")
_INTERNAL_HOST_SUFFIXES: tuple[str, ...] = (".svc", ".svc.cluster.local", ".internal", ".local")
_NON_CANONICAL_IPV4_PART_RE = re.compile(r"\A(?:0[xX][0-9a-fA-F]+|0[0-7]+|[0-9]+)\Z")


def _parse_ip_including_non_canonical(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse canonical IP literals plus non-canonical decimal/octal/hex IPv4 encodings."""
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        pass
    parts = hostname.split(".")
    if 1 <= len(parts) <= 4 and all(_NON_CANONICAL_IPV4_PART_RE.fullmatch(part) for part in parts):
        parsed_parts: list[int] = []
        for part in parts:
            try:
                if part.startswith(("0x", "0X")):
                    parsed_parts.append(int(part, 16))
                elif len(part) > 1 and part.startswith("0"):
                    parsed_parts.append(int(part, 8))
                else:
                    parsed_parts.append(int(part, 10))
            except ValueError:
                return None
        if len(parsed_parts) == 1:
            value = parsed_parts[0]
        elif len(parsed_parts) == 2:
            if parsed_parts[0] > 0xFF or parsed_parts[1] > 0xFFFFFF:
                return None
            value = (parsed_parts[0] << 24) | parsed_parts[1]
        elif len(parsed_parts) == 3:
            if parsed_parts[0] > 0xFF or parsed_parts[1] > 0xFF or parsed_parts[2] > 0xFFFF:
                return None
            value = (parsed_parts[0] << 24) | (parsed_parts[1] << 16) | parsed_parts[2]
        else:
            if any(p > 0xFF for p in parsed_parts):
                return None
            value = (parsed_parts[0] << 24) | (parsed_parts[1] << 16) | (parsed_parts[2] << 8) | parsed_parts[3]
        if 0 <= value <= 0xFFFFFFFF:
            return ipaddress.IPv4Address(value)
    return None


def _extract_embedded_ipv4(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    """Extract embedded IPv4 addresses across mapped, compatible, 6to4, Teredo, and NAT64 IPv6 encodings."""
    embedded: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        embedded.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        embedded.append(ip.sixtofour)
    if ip.teredo is not None:
        embedded.extend(ip.teredo)
    if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL:
        embedded.append(ipaddress.IPv4Address(ip.packed[12:16]))
    # Deprecated IPv4-compatible IPv6 (::a.b.c.d), excluding unspecified :: and loopback ::1.
    if ip.packed[:12] == b"\x00" * 12 and not ip.is_unspecified and not ip.is_loopback:
        embedded.append(ipaddress.IPv4Address(ip.packed[12:16]))
    return embedded


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool) -> bool:
    """Return True if an IP (or any IPv4 embedded inside IPv6) targets metadata, link-local, 0/8, unspecified, multicast, or disallowed loopback."""
    if isinstance(ip, ipaddress.IPv4Address):
        if str(ip) in _METADATA_IPS or ip in _IPV4_THIS_NETWORK:
            return True
    elif ip in _IMDSV2_IPV6_NETWORK or ip in _IPV6_DEPRECATED_SITE_LOCAL:
        return True
    else:
        for v4 in _extract_embedded_ipv4(ip):
            if _is_blocked_ip(v4, allow_loopback=allow_loopback):
                return True
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return True
    return bool(ip.is_loopback and not allow_loopback)


def _is_v4_private_or_non_global(v4: ipaddress.IPv4Address) -> bool:
    return v4.is_private or (not v4.is_global) or v4 in _IPV4_CGNAT


def _ip_privacy_flags(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> tuple[bool, bool, bool]:
    """Return (any_private_or_non_global, all_private_or_non_global, is_exact_loopback).

    - Rejects public targets when ``allow_private_host=False`` if ``any_private`` is True
      (catches mixed Teredo public+private pairs).
    - Allows plain ``http://`` when ``allow_private_host=True`` only if ``all_private`` is True
      (rejects 6to4/Teredo/NAT64 wrapping public IPv4 addresses).
    """
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _extract_embedded_ipv4(ip)
        if embedded:
            flags = [_is_v4_private_or_non_global(v4) for v4 in embedded]
            return (any(flags), all(flags), False)
        base = ip.is_private or (not ip.is_global) or ip in _IPV6_DEPRECATED_SITE_LOCAL
        return (base, base, ip.is_loopback)
    base = _is_v4_private_or_non_global(ip)
    return (base, base, ip.is_loopback)


def _is_cluster_internal_hostname(hostname: str) -> bool:
    """Return True for single-label service names and standard cluster-internal DNS suffixes."""
    if "." not in hostname:
        return True
    return hostname.endswith(_INTERNAL_HOST_SUFFIXES)


def validate_mcp_url(
    raw_url: str,
    *,
    transport: str,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
) -> str:
    """Validate an HTTP-only MCP server URL with fail-closed SSRF checks.

    - Only ``streamable_http`` and ``sse`` transports are permitted (never ``stdio``).
    - External hosts require ``https://``.
    - Private/cluster-internal ``http://`` requires ``allow_private_host=True``.
    - Always blocks ``169.254.169.254``, ``fd00:ec2::254`` (IMDSv2 IPv6), ``0.0.0.0/8``,
      link-local, cloud metadata hosts, embedded IPv4-in-IPv6 metadata, unspecified/multicast IPs,
      embedded credentials, query strings, fragments, backslashes, and whitespace/control chars.
    - Raw loopback (``127.0.0.0/8``, ``::1``, ``localhost``) is blocked unless ``allow_loopback=True``
      (never exposed as an HTTP API field).
    """
    if not isinstance(transport, str) or transport not in VALID_MCP_TRANSPORTS:
        raise ValueError(f"Unsupported MCP transport '{transport}'. Only streamable_http and sse are allowed.")
    if not isinstance(raw_url, str):
        raise ValueError("MCP server URL must be a string.")
    if not raw_url or raw_url != raw_url.strip():
        raise ValueError("MCP server URL must be non-empty without leading or trailing whitespace.")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in raw_url):
        raise ValueError("MCP server URL must not contain whitespace, control characters, or backslashes.")
    if "?" in raw_url or "#" in raw_url:
        raise ValueError("MCP server URL must not contain query parameters or fragments.")
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid MCP server URL: {exc}") from exc

    if parsed.scheme not in ("http", "https"):
        raise ValueError("MCP server URL must use https:// (or http:// only when allow_private_host is enabled).")
    if not parsed.hostname:
        raise ValueError("MCP server URL must include a hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("MCP server URL must not contain embedded credentials.")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("MCP server URL port must be between 1 and 65535.")

    hostname = parsed.hostname.lower().rstrip(".")
    if not hostname:
        raise ValueError("MCP server URL must include a valid hostname.")
    if hostname in _METADATA_HOSTS:
        raise ValueError(f"MCP server URL host '{hostname}' is a blocked cloud metadata endpoint.")
    if not all(ord(ch) < 128 for ch in hostname):
        raise ValueError("MCP server URL hostname must be ASCII.")

    ip = _parse_ip_including_non_canonical(hostname)
    if ip is not None:
        if _is_blocked_ip(ip, allow_loopback=allow_loopback):
            raise ValueError(
                f"MCP server URL IP '{ip}' is blocked by SSRF policy (metadata/link-local/unspecified/loopback)."
            )
        _any_private, all_private, effective_loopback = _ip_privacy_flags(ip)
        if parsed.scheme == "http" and not (effective_loopback and allow_loopback):
            if not allow_private_host:
                raise ValueError(
                    "External MCP server URLs must use https:// (set allow_private_host for internal http://)."
                )
            if not all_private:
                raise ValueError("allow_private_host permits http:// only for private or cluster-internal hosts.")
        return raw_url.rstrip("/")

    if hostname == "localhost" or hostname.endswith(".localhost"):
        if not allow_loopback:
            raise ValueError("MCP server URL must not target localhost.")
        return raw_url.rstrip("/")

    if parsed.scheme == "http":
        if not allow_private_host:
            raise ValueError(
                "External MCP server URLs must use https:// (set allow_private_host for internal http://)."
            )
        if not _is_cluster_internal_hostname(hostname):
            raise ValueError("allow_private_host permits http:// only for private or cluster-internal hosts.")

    return raw_url.rstrip("/")


def validate_clone_url(
    raw_url: str,
    *,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
) -> str:
    """Validate a repository Git clone URL with fail-closed SSRF checks.

    - Requires ``https://`` (or ``http://`` strictly for exact loopback when ``allow_loopback=True``).
    - Always blocks cloud metadata, IMDSv2 IPv6 (``fd00:ec2::/64``), ``0.0.0.0/8``, link-local,
      embedded IPv4-in-IPv6 metadata, unspecified, multicast, embedded credentials, query strings,
      fragments, backslashes, and whitespace/control characters.
    - Blocks private IPs and cluster-internal hostnames unless ``allow_private_host=True``.
    """
    if not isinstance(raw_url, str):
        raise ValueError("'clone_url' must be a string.")
    if not raw_url or raw_url != raw_url.strip():
        raise ValueError("'clone_url' must be non-empty without leading or trailing whitespace.")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in raw_url):
        raise ValueError("'clone_url' must not contain whitespace, control characters, or backslashes.")
    if "?" in raw_url or "#" in raw_url:
        raise ValueError("'clone_url' must not contain query parameters or fragments.")
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid 'clone_url': {exc}") from exc
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("'clone_url' must not contain embedded credentials.")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("'clone_url' port must be between 1 and 65535.")
    if parsed.scheme not in ("http", "https"):
        raise ValueError("'clone_url' must use https:// (or http://localhost|127.0.0.1|::1 for local dev).")
    if not parsed.hostname:
        raise ValueError("'clone_url' must include a valid hostname.")
    hostname = parsed.hostname.lower().rstrip(".")
    if not hostname:
        raise ValueError("'clone_url' must include a valid hostname.")
    if hostname in _METADATA_HOSTS:
        raise ValueError(f"'clone_url' host '{hostname}' is a blocked cloud metadata endpoint.")
    if not all(ord(ch) < 128 for ch in hostname):
        raise ValueError("'clone_url' hostname must be ASCII.")

    ip = _parse_ip_including_non_canonical(hostname)
    if ip is not None:
        if _is_blocked_ip(ip, allow_loopback=allow_loopback):
            raise ValueError(f"'clone_url' IP '{ip}' is blocked by SSRF policy.")
        any_private, _all_private, effective_loopback = _ip_privacy_flags(ip)
        if any_private and not (effective_loopback and allow_loopback) and not allow_private_host:
            raise ValueError("'clone_url' must not target private IPs unless allow_private_host is enabled.")
        if parsed.scheme == "http" and not (effective_loopback and allow_loopback):
            raise ValueError("'clone_url' must use https:// (or http://localhost|127.0.0.1|::1 for local dev).")
        return raw_url

    if hostname == "localhost" or hostname.endswith(".localhost"):
        if not allow_loopback or hostname != "localhost":
            raise ValueError("'clone_url' must not target localhost.")
        return raw_url
    if parsed.scheme == "http":
        raise ValueError("'clone_url' must use https:// (or http://localhost|127.0.0.1|::1 for local dev).")
    if _is_cluster_internal_hostname(hostname) and not allow_private_host:
        raise ValueError("'clone_url' must not target cluster-internal hostnames unless allow_private_host is enabled.")
    return raw_url
