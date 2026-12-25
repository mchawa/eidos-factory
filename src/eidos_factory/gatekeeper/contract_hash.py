"""Canonical contract hashing for Option 1 single-PR SpecDelta approval checks."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

DEFAULT_HASH_SECTIONS: tuple[str, ...] = ("mutations", "expect")


def _normalize_value(value: Any) -> Any:
    """Recursively normalize YAML-decoded values for deterministic JSON hashing."""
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

    Lifecycle metadata such as ``status`` and ``vcs`` are excluded unless explicitly listed,
    allowing Stage 2 to flip ``status: applied`` and rebase without invalidating approval
    while failing closed if ``mutations`` or ``expect`` change.
    """
    selected: dict[str, Any] = {}
    for section in sorted(set(sections)):
        if section in frontmatter:
            selected[section] = _normalize_value(frontmatter[section])
    payload = json.dumps(selected, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def verify_contract_hash(
    frontmatter: Mapping[str, Any],
    expected_hash: str,
    *,
    sections: Iterable[str] = DEFAULT_HASH_SECTIONS,
) -> bool:
    """Verify that a SpecDelta's approved contract sections still match expected_hash."""
    actual_hash = compute_contract_hash(frontmatter, sections=sections)
    return actual_hash == expected_hash.strip().lower()
