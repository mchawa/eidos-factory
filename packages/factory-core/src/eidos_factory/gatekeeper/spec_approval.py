"""Option 1 single-PR SpecDelta approval frontmatter parsing and verification."""

from __future__ import annotations

import hmac
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from eidos_factory.config.loader import FactoryConfigError, load_unique_yaml_mapping
from eidos_factory.gatekeeper.contract_hash import DEFAULT_HASH_SECTIONS, compute_contract_hash


class SpecApprovalError(ValueError):
    """Raised when a SpecDelta markdown document cannot be parsed safely."""


@dataclass(frozen=True, slots=True)
class SpecApprovalCheckResult:
    """Deterministic result of verifying a SpecDelta against its approved contract hash."""

    approved: bool
    expected_hash: str
    actual_hash: str | None
    reason: str


def parse_spec_delta_frontmatter(markdown_text: str) -> dict[str, Any]:
    """Parse YAML frontmatter from a SpecDelta markdown document, failing closed."""
    normalized = markdown_text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].rstrip(" \t") != "---":
        raise SpecApprovalError("SpecDelta markdown must start with a '---' YAML frontmatter delimiter.")
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].rstrip(" \t") == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise SpecApprovalError("SpecDelta YAML frontmatter is missing its closing '---' delimiter.")
    yaml_block = "\n".join(lines[1:end_idx])
    try:
        frontmatter = load_unique_yaml_mapping(yaml_block, root_label="SpecDelta frontmatter")
    except FactoryConfigError as exc:
        raise SpecApprovalError(str(exc)) from exc
    return frontmatter


def compute_delta_contract_hash(
    markdown_text: str,
    *,
    sections: Iterable[str] = DEFAULT_HASH_SECTIONS,
) -> str:
    """Parse a SpecDelta markdown file and return its canonical contract SHA-256 hash."""
    frontmatter = parse_spec_delta_frontmatter(markdown_text)
    extract_delta_mutations(frontmatter)
    section_set = set(sections)
    if "mutations" not in section_set:
        raise SpecApprovalError("Contract hash sections must include 'mutations'.")
    # Bind SpecDelta identity (type/id) alongside contract sections so Stage 2 cannot swap targets/IDs.
    effective_sections = tuple(sorted(section_set | {"type", "id"}))
    try:
        return compute_contract_hash(frontmatter, sections=effective_sections)
    except (ValueError, TypeError) as exc:
        raise SpecApprovalError(str(exc)) from exc


def evaluate_spec_approval(
    current_delta_md: str,
    approved_hash: str,
    *,
    base_delta_md: str | None = None,
    sections: Iterable[str] = DEFAULT_HASH_SECTIONS,
) -> SpecApprovalCheckResult:
    """Verify current SpecDelta matches approved_hash (and optional base_delta_md) with constant-time compare."""
    expected = approved_hash.strip().lower()
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        return SpecApprovalCheckResult(
            approved=False,
            expected_hash=expected,
            actual_hash=None,
            reason="Approved contract hash must be a 64-character lowercase SHA-256 hex digest.",
        )

    if base_delta_md is not None:
        try:
            base_hash = compute_delta_contract_hash(base_delta_md, sections=sections)
        except SpecApprovalError as exc:
            return SpecApprovalCheckResult(
                approved=False,
                expected_hash=expected,
                actual_hash=None,
                reason=f"Base SpecDelta invalid: {exc}",
            )
        if not hmac.compare_digest(base_hash, expected):
            return SpecApprovalCheckResult(
                approved=False,
                expected_hash=expected,
                actual_hash=base_hash,
                reason="Base SpecDelta contract hash does not match approved_contract_hash.",
            )

    try:
        actual_hash = compute_delta_contract_hash(current_delta_md, sections=sections)
    except SpecApprovalError as exc:
        return SpecApprovalCheckResult(
            approved=False,
            expected_hash=expected,
            actual_hash=None,
            reason=f"Current SpecDelta invalid: {exc}",
        )

    if not hmac.compare_digest(actual_hash, expected):
        return SpecApprovalCheckResult(
            approved=False,
            expected_hash=expected,
            actual_hash=actual_hash,
            reason="Approved contract hash mismatch: mutations or expect sections were altered.",
        )
    return SpecApprovalCheckResult(
        approved=True,
        expected_hash=expected,
        actual_hash=actual_hash,
        reason="SpecDelta contract hash matches approved baseline.",
    )


def extract_delta_mutations(frontmatter: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return non-empty validated mutation mappings from parsed SpecDelta frontmatter."""
    raw = frontmatter.get("mutations")
    if not isinstance(raw, list) or not raw:
        raise SpecApprovalError("SpecDelta 'mutations' must be a non-empty list.")
    mutations: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise SpecApprovalError("Each SpecDelta mutation entry must be a mapping.")
        mutations.append(dict(item))
    return mutations
