"""Canonical contract hashing for Option 1 single-PR SpecDelta approval checks."""

from __future__ import annotations

import hashlib
import hmac
import math
from collections.abc import Iterable, Mapping
from typing import Any

import orjson

DEFAULT_HASH_SECTIONS: tuple[str, ...] = ("mutations", "expect")
_MAX_DEPTH = 32
_MAX_NODES = 20_000
_MAX_STRING_BYTES = 4 * 1024 * 1024


def _normalize_value(
    value: Any,
    *,
    depth: int = 0,
    seen_containers: set[int] | None = None,
    budget: list[int] | None = None,
) -> Any:
    """Recursively normalize YAML-decoded values for deterministic JSON hashing without altering semantic whitespace."""
    if seen_containers is None:
        seen_containers = set()
    if budget is None:
        budget = [0, 0]
    budget[0] += 1
    if budget[0] > _MAX_NODES:
        raise ValueError(f"Contract hash payload exceeds maximum node budget ({_MAX_NODES}).")
    if depth > _MAX_DEPTH:
        raise ValueError(f"Contract hash payload exceeds maximum nesting depth ({_MAX_DEPTH}).")

    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite float values (NaN/Infinity) are not allowed in contract hash payloads.")
    if isinstance(value, str):
        # Preserve exact spaces/tabs/newlines (semantic for expect.body.contains/not_contains); normalize line endings only.
        normalized_str = value.replace("\r\n", "\n").replace("\r", "\n")
        budget[1] += len(normalized_str.encode("utf-8"))
        if budget[1] > _MAX_STRING_BYTES:
            raise ValueError(f"Contract hash payload exceeds maximum string byte budget ({_MAX_STRING_BYTES}).")
        return normalized_str
    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in seen_containers:
            raise ValueError("Shared mapping references (YAML aliases) are not allowed in contract hash payloads.")
        seen_containers.add(obj_id)
        normalized: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError(
                    f"Non-string mapping key ({type(k).__name__}: {k!r}) is not allowed in contract hash payloads."
                )
            budget[1] += len(k.encode("utf-8"))
            if budget[1] > _MAX_STRING_BYTES:
                raise ValueError(f"Contract hash payload exceeds maximum string byte budget ({_MAX_STRING_BYTES}).")
            normalized[k] = _normalize_value(v, depth=depth + 1, seen_containers=seen_containers, budget=budget)
        return dict(sorted(normalized.items()))
    if isinstance(value, list):
        obj_id = id(value)
        if obj_id in seen_containers:
            raise ValueError("Shared sequence references (YAML aliases) are not allowed in contract hash payloads.")
        seen_containers.add(obj_id)
        return [
            _normalize_value(item, depth=depth + 1, seen_containers=seen_containers, budget=budget) for item in value
        ]
    return value


def compute_contract_hash(
    frontmatter: Mapping[str, Any],
    *,
    sections: Iterable[str] = DEFAULT_HASH_SECTIONS,
) -> str:
    """Return the canonical SHA-256 hex digest of approved SpecDelta contract sections.

    Hashes compact, key-sorted UTF-8 JSON via ``orjson`` preserving exact string whitespace
    (CRLF/CR normalized to LF only). Non-finite floats, non-string nested mapping keys,
    and shared YAML alias containers are rejected. Lifecycle metadata such as ``status`` and
    ``vcs`` are excluded unless explicitly listed, allowing Stage 2 to flip ``status: applied``
    and rebase without invalidating approval while failing closed if ``mutations`` or ``expect`` change.
    """
    seen_containers: set[int] = set()
    budget = [0, 0]
    selected: dict[str, Any] = {}
    for section in sorted(set(sections)):
        if section in frontmatter:
            selected[section] = _normalize_value(
                frontmatter[section],
                depth=1,
                seen_containers=seen_containers,
                budget=budget,
            )
    payload = orjson.dumps(selected, option=orjson.OPT_SORT_KEYS)
    return hashlib.sha256(payload).hexdigest()


def verify_contract_hash(
    frontmatter: Mapping[str, Any],
    expected_hash: str,
    *,
    sections: Iterable[str] = DEFAULT_HASH_SECTIONS,
) -> bool:
    """Verify that a SpecDelta's approved contract sections match a valid 64-hex SHA-256 digest in constant time."""
    expected = expected_hash.strip().lower()
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        return False
    actual_hash = compute_contract_hash(frontmatter, sections=sections)
    return hmac.compare_digest(actual_hash, expected)
