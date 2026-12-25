"""Canonical contract hashing for Option 1 single-PR SpecDelta approval checks."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable, Mapping
from typing import Any

import orjson

DEFAULT_HASH_SECTIONS: tuple[str, ...] = ("mutations", "expect")


def _normalize_value(value: Any) -> Any:
    """Recursively normalize YAML-decoded values for deterministic JSON hashing."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite float values (NaN/Infinity) are not allowed in contract hash payloads.")
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for k, v in sorted(value.items(), key=lambda item: (str(item[0]), type(item[0]).__qualname__)):
            key_str = str(k)
            if key_str in normalized:
                raise ValueError(f"Colliding mapping key '{key_str}' after string normalization.")
            normalized[key_str] = _normalize_value(v)
        return normalized
    if isinstance(value, list):
        return [_normalize_value(item) for item in value]
    return value


def compute_contract_hash(
    frontmatter: Mapping[str, Any],
    *,
    sections: Iterable[str] = DEFAULT_HASH_SECTIONS,
) -> str:
    """Return the canonical SHA-256 hex digest of approved SpecDelta contract sections.

    Hashes compact, key-sorted UTF-8 JSON via ``orjson`` (note: distinct from pre-3.14
    ``ensure_ascii=True`` digests whenever hashed text contains non-ASCII characters).
    Non-finite floats are rejected so ``.nan``/``.inf`` cannot collide with ``null``.
    Lifecycle metadata such as ``status`` and ``vcs`` are excluded unless explicitly listed,
    allowing Stage 2 to flip ``status: applied`` and rebase without invalidating approval
    while failing closed if ``mutations`` or ``expect`` change.
    """
    selected: dict[str, Any] = {}
    for section in sorted(set(sections)):
        if section in frontmatter:
            selected[section] = _normalize_value(frontmatter[section])
    payload = orjson.dumps(selected, option=orjson.OPT_SORT_KEYS)
    return hashlib.sha256(payload).hexdigest()


def verify_contract_hash(
    frontmatter: Mapping[str, Any],
    expected_hash: str,
    *,
    sections: Iterable[str] = DEFAULT_HASH_SECTIONS,
) -> bool:
    """Verify that a SpecDelta's approved contract sections still match expected_hash."""
    actual_hash = compute_contract_hash(frontmatter, sections=sections)
    return actual_hash == expected_hash.strip().lower()
