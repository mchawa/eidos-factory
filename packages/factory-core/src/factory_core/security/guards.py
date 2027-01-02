"""SSRF-hardened Git clone URL validation, secret-env denylist/allowlist enforcement, and secret redaction."""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Collection, Mapping
from pathlib import Path
from urllib.parse import quote, urlsplit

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
_IPV4_BROADCAST = ipaddress.IPv4Address("255.255.255.255")
_IPV4_CGNAT = ipaddress.IPv4Network("100.64.0.0/10")
_IPV6_DEPRECATED_SITE_LOCAL = ipaddress.IPv6Network("fec0::/10")
_IMDSV2_IPV6_NETWORK = ipaddress.IPv6Network("fd00:ec2::/64")
_SIIT_IPV4_TRANSLATED = ipaddress.IPv6Network("::ffff:0:0:0/96")
_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.IPv6Network("64:ff9b:1::/48")
_INTERNAL_HOST_SUFFIXES: tuple[str, ...] = (".svc", ".svc.cluster.local", ".internal", ".local")
_NON_CANONICAL_IPV4_PART_RE = re.compile(r"\A(?:0[xX][0-9a-fA-F]+|0[0-7]+|[0-9]+)\Z")

DEFAULT_FORBIDDEN_SECRET_ENVS: frozenset[str] = frozenset(
    {
        "DATABASE_URL",
        "ADMIN_API_TOKEN",
        "EMBED_INTERNAL_TOKEN",
        "EMBED_UPSTREAM_API_KEY",
        "CONSOLE_SESSION_SECRET",
        "PORTAL_SIGNING_SECRET",
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "TERM",
        "USER",
        "SHELL",
        "PWD",
    }
)
FORBIDDEN_SECRET_ENV_NAMES: frozenset[str] = DEFAULT_FORBIDDEN_SECRET_ENVS
FORBIDDEN_SECRET_ENV_PREFIXES: tuple[str, ...] = (
    "LD_",
    "PYTHON",
    "UV_",
    "S3_",
    "RUSTFS_",
    "POSTGRES_",
    "PG",
    "EIDOS_",
    "EMBED_",
    "INDEXER_",
    "PORTAL_",
    "KUBERNETES_",
    "AWS_",
    "GOOGLE_",
    "AZURE_",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "API_INDEX_",
    "CONSOLE_",
    "ADMIN_",
)

_ENV_VAR_NAME_RE = re.compile(r"\A[A-Z][A-Z0-9_]{0,127}\Z")
_SLUG_SEGMENT_RE = re.compile(r"\A[a-z0-9._][a-z0-9._-]{0,127}\Z")
_FORBIDDEN_BRANCH_CHARS = frozenset({"~", "^", ":", "?", "*", "[", "]", "\\"})
_FORBIDDEN_BRANCH_PATTERN_CHARS = frozenset({"~", "^", ":", "[", "]", "\\"})
MAX_TRACKED_BRANCHES = 50
_PEM_MARKERS: tuple[str, ...] = (
    "-----begin",
    "-----end",
    "private key",
    "rsa private",
    "ec private",
    "openssh private",
    "proc-type:",
    "dek-info:",
)


def contains_pem_material(value: str) -> bool:
    """Return True if value appears to contain raw PEM headers or private key material."""
    lowered = value.lower()
    return any(marker in lowered for marker in _PEM_MARKERS)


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
    """Extract embedded IPv4 addresses across mapped, SIIT, compatible, 6to4, Teredo, and NAT64 IPv6 encodings."""
    embedded: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        embedded.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        embedded.append(ip.sixtofour)
    if ip.teredo is not None:
        embedded.extend(ip.teredo)
    if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL or ip in _SIIT_IPV4_TRANSLATED:
        embedded.append(ipaddress.IPv4Address(ip.packed[12:16]))
    # Deprecated IPv4-compatible IPv6 (::a.b.c.d), excluding unspecified :: and loopback ::1.
    if ip.packed[:12] == b"\x00" * 12 and not ip.is_unspecified and not ip.is_loopback:
        embedded.append(ipaddress.IPv4Address(ip.packed[12:16]))
    return embedded


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool) -> bool:
    """Return True if IP (or embedded IPv4 inside IPv6) targets metadata, broadcast, SIIT, link-local, 0/8, unspecified, multicast, or disallowed loopback."""
    if isinstance(ip, ipaddress.IPv4Address):
        if str(ip) in _METADATA_IPS or ip in _IPV4_THIS_NETWORK or ip == _IPV4_BROADCAST:
            return True
    elif ip in _IMDSV2_IPV6_NETWORK or ip in _IPV6_DEPRECATED_SITE_LOCAL or ip in _SIIT_IPV4_TRANSLATED:
        return True
    else:
        for v4 in _extract_embedded_ipv4(ip):
            if _is_blocked_ip(v4, allow_loopback=allow_loopback):
                return True
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return True
    return bool(ip.is_loopback and not allow_loopback)


def _is_metadata_host(hostname: str) -> bool:
    """Return True for known cloud metadata hosts and any subdomain under them (e.g. sub.metadata.google.internal)."""
    return hostname in _METADATA_HOSTS or any(hostname.endswith(f".{meta}") for meta in _METADATA_HOSTS)


def _is_v4_private_or_non_global(v4: ipaddress.IPv4Address) -> bool:
    return v4.is_private or (not v4.is_global) or v4 in _IPV4_CGNAT


def _ip_privacy_flags(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> tuple[bool, bool, bool]:
    """Return ``(any_private_or_non_global, all_private_or_non_global, is_exact_loopback)``.

    Handles Python 3.14 ``ipaddress`` traps:
    - ``100.64.0.0/10`` (CGNAT) has ``is_private=False`` and ``is_global=False``
    - ``fec0::/10`` (deprecated site-local) has ``is_private=False`` and ``is_global=True``
    - Mixed Teredo pairs embed both public and private IPv4 addresses (``any_private=True``, ``all_private=False``)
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
    """Return True for single-label service names and cluster-internal DNS suffixes."""
    if "." not in hostname:
        return True
    return hostname.endswith(_INTERNAL_HOST_SUFFIXES)


def validate_clone_url(
    url: str,
    *,
    forge: str | None = None,
    allow_local_paths: bool = False,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
) -> str:
    """Validate a Git clone URL with fail-closed SSRF checks.

    - Rejects ``file://`` URLs and local filesystem paths whenever ``allow_local_paths=False`` (default for HTTP APIs).
    - Requires ``https://`` (or ``http://`` strictly for exact loopback with ``allow_loopback=True``, or private/cluster-internal
      hosts when ``allow_private_host=True``).
    - Always blocks cloud metadata endpoints, IMDSv2 IPv6 (``fd00:ec2::/64``), ``0.0.0.0/8``, CGNAT ``100.64.0.0/10``,
      deprecated site-local ``fec0::/10``, mixed Teredo IPv6, link-local, unspecified/multicast IPs, embedded credentials,
      query strings, fragments, backslashes, and whitespace/control characters.
    """
    if not isinstance(url, str):
        raise ValueError("'clone_url' must be a string.")
    if not url or url != url.strip():
        raise ValueError("'clone_url' must be non-empty without leading or trailing whitespace.")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in url):
        raise ValueError("'clone_url' must not contain whitespace, control characters, or backslashes.")

    if "://" not in url:
        if not allow_local_paths:
            raise ValueError("'clone_url' must use https:// (local filesystem paths are forbidden).")
        if forge is not None and forge != "bare_git":
            raise ValueError(f"Local clone paths are only permitted for forge='bare_git', not {forge!r}.")
        if url.startswith("-"):
            raise ValueError("Local 'clone_url' path must not start with '-'.")
        parts = Path(url).parts
        if ".." in parts or not Path(url).is_absolute():
            raise ValueError("Local 'clone_url' must be an absolute path without '..' traversal segments.")
        return url

    if "?" in url or "#" in url:
        raise ValueError("'clone_url' must not contain query parameters or fragments.")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid 'clone_url': {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme == "file":
        raise ValueError("'clone_url' must not use file:// URLs.")
    if scheme not in ("http", "https"):
        raise ValueError("'clone_url' must use https:// (unsupported scheme).")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("'clone_url' must not contain embedded credentials.")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("'clone_url' port must be between 1 and 65535.")
    if not parsed.hostname:
        raise ValueError("'clone_url' must include a valid hostname.")

    hostname = parsed.hostname.lower().rstrip(".")
    if not hostname:
        raise ValueError("'clone_url' must include a valid hostname.")
    if _is_metadata_host(hostname):
        raise ValueError(f"'clone_url' host '{hostname}' is a blocked cloud metadata endpoint.")
    if not all(ord(ch) < 128 for ch in hostname):
        raise ValueError("'clone_url' hostname must be ASCII.")

    ip = _parse_ip_including_non_canonical(hostname)
    if ip is not None:
        if _is_blocked_ip(ip, allow_loopback=allow_loopback):
            raise ValueError(f"'clone_url' IP '{ip}' is blocked by SSRF policy.")
        any_private, all_private, effective_loopback = _ip_privacy_flags(ip)
        if any_private and not (effective_loopback and allow_loopback) and not allow_private_host:
            raise ValueError("'clone_url' must not target private or non-global IPs unless allow_private_host=True.")
        if (
            scheme == "http"
            and not (effective_loopback and allow_loopback)
            and (not allow_private_host or not all_private)
        ):
            raise ValueError("'clone_url' must use https:// for public or mixed-visibility IP targets.")
        return url

    if hostname == "localhost" or hostname.endswith(".localhost"):
        if not allow_loopback or hostname != "localhost":
            raise ValueError("'clone_url' must not target localhost.")
        return url

    if scheme == "http":
        if not allow_private_host or not _is_cluster_internal_hostname(hostname):
            raise ValueError("'clone_url' must use https:// (plain http:// is forbidden for external hosts).")
        return url

    if _is_cluster_internal_hostname(hostname) and not allow_private_host:
        raise ValueError("'clone_url' must not target cluster-internal hostnames unless allow_private_host=True.")
    return url


def parse_allowed_secret_envs(raw: str | None) -> frozenset[str] | None:
    """Parse comma-separated ALLOWED_SECRET_ENVS into a normalized frozenset, or None if unset/blank."""
    if raw is None or not raw.strip():
        return None
    allowed: set[str] = set()
    for part in raw.split(","):
        cleaned = part.strip().upper()
        if cleaned:
            if not _ENV_VAR_NAME_RE.fullmatch(cleaned):
                raise ValueError(f"Invalid environment variable name in ALLOWED_SECRET_ENVS: {part!r}")
            allowed.add(cleaned)
    return frozenset(allowed) if allowed else None


def validate_secret_env_ref(
    value: str | None,
    *,
    label: str = "secret_env",
    allowed_envs: Collection[str] | None = None,
) -> str | None:
    """Validate an environment variable reference against the built-in hard denylist and optional ALLOWED_SECRET_ENVS."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"'{label}' must be a string environment variable name.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if contains_pem_material(cleaned):
        raise ValueError(f"'{label}' must not contain raw private key or PEM material.")
    if not _ENV_VAR_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            f"'{label}' must be an uppercase POSIX environment variable name (e.g. GITHUB_TOKEN), not a raw secret."
        )
    if cleaned in DEFAULT_FORBIDDEN_SECRET_ENVS or cleaned.startswith(FORBIDDEN_SECRET_ENV_PREFIXES):
        raise ValueError(f"'{label}' references forbidden control-plane or runtime environment variable '{cleaned}'.")
    if allowed_envs is not None:
        normalized_allow = {name.strip().upper() for name in allowed_envs if name.strip()}
        if cleaned not in normalized_allow:
            raise ValueError(f"'{label}' environment variable '{cleaned}' is not in ALLOWED_SECRET_ENVS.")
    return cleaned


def _validate_branch_segments(cleaned: str, *, label: str, original: str) -> None:
    """Validate every '/'-separated Git ref path segment (no empty, leading '.', or '.lock' segments)."""
    for seg in cleaned.split("/"):
        if not seg or seg.startswith(".") or seg.endswith(".lock"):
            raise ValueError(f"Invalid Git {label}: {original!r}")


def validate_branch_name(branch: str) -> str:
    """Validate a Git branch name against option injection, traversal, non-ASCII, and illegal Git ref characters."""
    if not isinstance(branch, str):
        raise ValueError("Branch name must be a string.")
    cleaned = branch.strip()
    if not cleaned or len(cleaned) > 255:
        raise ValueError("Branch name must be between 1 and 255 characters.")
    if cleaned.startswith(("-", "/", ".")) or cleaned.endswith(("/", ".", ".lock")):
        raise ValueError(f"Invalid Git branch name: {branch!r}")
    if ".." in cleaned or "@{" in cleaned or "//" in cleaned:
        raise ValueError(f"Invalid Git branch name: {branch!r}")
    if any(not (0x21 <= ord(ch) <= 0x7E) or ch in _FORBIDDEN_BRANCH_CHARS for ch in cleaned):
        raise ValueError(f"Invalid characters in Git branch name: {branch!r}")
    _validate_branch_segments(cleaned, label="branch name", original=branch)
    return cleaned


def validate_branch_pattern(pattern: str) -> str:
    """Validate a Git branch name or glob pattern (supports *, **, ?; rejects non-ASCII, traversal, and illegal ref chars)."""
    if not isinstance(pattern, str):
        raise ValueError("Branch pattern must be a string.")
    cleaned = pattern.strip()
    if not cleaned or len(cleaned) > 255:
        raise ValueError("Branch pattern must be between 1 and 255 characters.")
    if cleaned.startswith(("-", "/", ".")) or cleaned.endswith(("/", ".", ".lock")):
        raise ValueError(f"Invalid Git branch pattern: {pattern!r}")
    if ".." in cleaned or "@{" in cleaned or "//" in cleaned or "***" in cleaned:
        raise ValueError(f"Invalid Git branch pattern: {pattern!r}")
    if any(not (0x21 <= ord(ch) <= 0x7E) or ch in _FORBIDDEN_BRANCH_PATTERN_CHARS for ch in cleaned):
        raise ValueError(f"Invalid characters in Git branch pattern: {pattern!r}")
    _validate_branch_segments(cleaned, label="branch pattern", original=pattern)
    return cleaned


def validate_tracked_branches(
    patterns: Collection[str] | None,
    *,
    default_branch: str = "main",
) -> tuple[str, ...]:
    """Validate and deduplicate tracked branch patterns, defaulting empty/None input to (default_branch,)."""
    safe_default = validate_branch_name(default_branch)
    if patterns is None:
        return (safe_default,)
    if isinstance(patterns, (str, bytes)):
        raise ValueError("tracked_branches must be a list of branch names or glob patterns.")
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in patterns:
        if not isinstance(raw, str):
            raise ValueError("Each tracked_branches entry must be a string.")
        cleaned = raw.strip()
        if not cleaned:
            continue
        validated = validate_branch_pattern(cleaned)
        if validated not in seen:
            seen.add(validated)
            deduped.append(validated)
    if not deduped:
        return (safe_default,)
    if len(deduped) > MAX_TRACKED_BRANCHES:
        raise ValueError(f"tracked_branches supports at most {MAX_TRACKED_BRANCHES} patterns per repository.")
    return tuple(deduped)


def _match_glob_nfa(branch: str, pattern: str) -> bool:
    """Polynomial-time O(|B|*|P|) Thompson NFA handling segment '**' (leading/middle/trailing) and inline '**'."""
    collapsed: list[str] = []
    for seg in pattern.split("/"):
        if seg == "**" and collapsed and collapsed[-1] == "**":
            continue
        collapsed.append(seg)
    if collapsed == ["**"]:
        return True

    # Forward-only epsilon adjacency list and character transitions: (kind, literal_char, target_state).
    eps: list[list[int]] = [[]]
    trans: list[list[tuple[str, str, int]]] = [[]]

    def _new_state() -> int:
        eps.append([])
        trans.append([])
        return len(eps) - 1

    cur = 0
    num_segs = len(collapsed)
    for seg_idx, seg in enumerate(collapsed):
        is_last = seg_idx == num_segs - 1
        if seg == "**" and not is_last:
            # Leading '**/' or middle '/**/' matches zero segments (bypass) OR 1+ prefix chars + '/'.
            loop_s = _new_state()
            after_s = _new_state()
            eps[cur].append(loop_s)
            eps[cur].append(after_s)
            trans[loop_s].append(("any", "", loop_s))
            trans[loop_s].append(("lit", "/", after_s))
            cur = after_s
            continue
        if seg == "**":
            # Trailing '/**' (after the preceding segment's literal '/') requires at least one character.
            end_s = _new_state()
            trans[cur].append(("any", "", end_s))
            trans[end_s].append(("any", "", end_s))
            cur = end_s
            continue

        idx = 0
        seg_len = len(seg)
        while idx < seg_len:
            if seg[idx : idx + 2] == "**":
                edge = ("any", "", cur)
                if edge not in trans[cur]:
                    trans[cur].append(edge)
                idx += 2
            elif seg[idx] == "*":
                edge = ("non_slash", "", cur)
                if ("any", "", cur) not in trans[cur] and edge not in trans[cur]:
                    trans[cur].append(edge)
                idx += 1
            elif seg[idx] == "?":
                nxt = _new_state()
                trans[cur].append(("non_slash", "", nxt))
                cur = nxt
                idx += 1
            else:
                nxt = _new_state()
                trans[cur].append(("lit", seg[idx], nxt))
                cur = nxt
                idx += 1

        if not is_last:
            nxt = _new_state()
            trans[cur].append(("lit", "/", nxt))
            cur = nxt

    accept = cur

    def _closure(seed: set[int]) -> set[int]:
        out = set(seed)
        stack = list(seed)
        while stack:
            state = stack.pop()
            for target in eps[state]:
                if target not in out:
                    out.add(target)
                    stack.append(target)
        return out

    states = _closure({0})
    for ch in branch:
        next_states: set[int] = set()
        for state in states:
            for kind, val, target in trans[state]:
                if kind == "any":
                    next_states.add(target)
                elif kind == "non_slash":
                    if ch != "/":
                        next_states.add(target)
                elif ch == val:
                    next_states.add(target)
        if not next_states:
            return False
        states = _closure(next_states)
    return accept in states


def match_branch_pattern(branch: str, pattern: str) -> bool:
    """Case-sensitive, slash-aware, ReDoS-safe Git branch glob matcher.

    - Exact patterns match strictly via string equality.
    - ``*`` matches zero or more non-``/`` characters (single path segment).
    - ``?`` matches exactly one non-``/`` character.
    - ``**`` as a path segment matches zero or more segments (except trailing ``prefix/**``, which requires
      at least one segment after ``prefix/``). Inline ``**`` matches zero or more characters including ``/``.
    """
    if not branch or not pattern:
        return False
    if "*" not in pattern and "?" not in pattern:
        return branch == pattern
    return _match_glob_nfa(branch, pattern)


def match_tracked_branches(branch: str, patterns: Collection[str]) -> bool:
    """Return True if branch matches any configured tracked branch name or glob pattern (case-sensitive)."""
    if not branch or not patterns:
        return False
    return any(match_branch_pattern(branch, pat) for pat in patterns)


def validate_repo_slug(slug: str) -> str:
    """Validate and normalize a repository slug (owner/repo or nested GitLab group/subgroup/repo)."""
    if not isinstance(slug, str):
        raise ValueError("Repository slug must be a string.")
    cleaned = slug.strip().strip("/").lower()
    if "\\" in cleaned or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError(f"Invalid repository slug {slug!r}")
    segments = cleaned.split("/")
    if len(segments) < 2:
        raise ValueError(f"Repository slug must include owner and repo segments (e.g. 'org/repo'): {slug!r}")
    for seg in segments:
        if seg in ("", ".", "..") or ".." in seg or seg.endswith(".git") or not _SLUG_SEGMENT_RE.fullmatch(seg):
            raise ValueError(f"Invalid repository slug segment {seg!r} in {slug!r}")
    return cleaned


def default_clone_url_for_repo(forge: str, slug: str) -> str | None:
    """Derive the canonical HTTPS clone URL for github/gitlab repositories (None for bare_git)."""
    norm_slug = validate_repo_slug(slug)
    if forge == "github":
        return f"https://github.com/{norm_slug}.git"
    if forge == "gitlab":
        return f"https://gitlab.com/{norm_slug}.git"
    if forge == "bare_git":
        return None
    raise ValueError(f"Unsupported forge: {forge!r}")


def redact_secret(text: str, secret: str) -> str:
    """Scrub raw, stripped, repr-escaped, and URL-encoded forms of a secret value from logs or errors."""
    if not secret:
        return text
    out = text
    candidates: list[str] = []
    for cand in (
        secret,
        secret.strip(),
        repr(secret)[1:-1],
        repr(secret.strip())[1:-1],
        quote(secret, safe=""),
        quote(secret.strip(), safe=""),
    ):
        if cand and cand not in candidates:
            candidates.append(cand)
    for cand in sorted(candidates, key=len, reverse=True):
        if cand in out:
            out = out.replace(cand, "[REDACTED]")
    return out


_JWT_LIKE_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]*)?")
_GITHUB_TOKEN_RE = re.compile(r"gh[spour]_[A-Za-z0-9_]+")
_GITHUB_FINE_GRAINED_PAT_RE = re.compile(r"github_pat_[A-Za-z0-9_]+")
_GITLAB_TOKEN_RE = re.compile(r"glpat-[A-Za-z0-9._-]+")
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-{0,5}"
    r"(?:(?:\\r|\\n|\r|\n)+(?:(?:Proc-Type|DEK-Info):[ \t]*[A-Za-z0-9,._:-]+|[A-Za-z0-9+/=]+)"
    r"|[ \t]+[A-Za-z0-9+/=]{16,})*"
    r"(?:(?:\\r|\\n|[\r\n\t ])+(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY-{0,5}"
    r"|-----END [A-Z0-9 ]{0,40}(?=\r|\n|\\r|\\n|$)))?",
    re.IGNORECASE,
)


def redact_secrets(text: str, secrets_to_scrub: Collection[str] = ()) -> str:
    """Scrub multiple secret values (longest-first) plus PEM private keys, JWT-like, GitHub token/PAT, and GitLab PAT patterns."""
    out = text
    unique = sorted({item for item in secrets_to_scrub if item}, key=len, reverse=True)
    for secret in unique:
        out = redact_secret(out, secret)
    out = _PEM_PRIVATE_KEY_RE.sub("[REDACTED]", out)
    out = _JWT_LIKE_RE.sub("[REDACTED]", out)
    out = _GITHUB_TOKEN_RE.sub("[REDACTED]", out)
    out = _GITHUB_FINE_GRAINED_PAT_RE.sub("[REDACTED]", out)
    out = _GITLAB_TOKEN_RE.sub("[REDACTED]", out)
    return out


def resolve_secret_env(
    env_var_name: str,
    *,
    host_env: Mapping[str, str] | None = None,
    allowed_envs: Collection[str] | None = None,
) -> str:
    """Validate an env var reference against denylist/allowlist and resolve its non-empty secret value."""
    validated = validate_secret_env_ref(env_var_name, label="secret_env", allowed_envs=allowed_envs)
    if not validated:
        raise ValueError("Secret environment variable name must not be empty.")
    source = os.environ if host_env is None else host_env
    raw = source.get(validated, "")
    stripped = raw.strip()
    if not stripped:
        raise KeyError(f"Required secret environment variable '{validated}' is not set.")
    if "\r" in stripped or "\n" in stripped or "\x00" in stripped:
        raise ValueError(f"Secret environment variable '{validated}' contains forbidden control characters.")
    return stripped


__all__ = [
    "DEFAULT_FORBIDDEN_SECRET_ENVS",
    "FORBIDDEN_SECRET_ENV_NAMES",
    "FORBIDDEN_SECRET_ENV_PREFIXES",
    "MAX_TRACKED_BRANCHES",
    "contains_pem_material",
    "default_clone_url_for_repo",
    "match_branch_pattern",
    "match_tracked_branches",
    "parse_allowed_secret_envs",
    "redact_secret",
    "redact_secrets",
    "resolve_secret_env",
    "validate_branch_name",
    "validate_branch_pattern",
    "validate_clone_url",
    "validate_repo_slug",
    "validate_secret_env_ref",
    "validate_tracked_branches",
]
