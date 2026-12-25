"""Tests for canonical Option 1 SpecDelta contract hashing."""

from __future__ import annotations

import pytest

from eidos_factory.gatekeeper import compute_contract_hash, verify_contract_hash


def test_contract_hash_ignores_status_and_vcs_and_detects_tampering() -> None:
    """Verify INV-CONTRACT-HASH-STABLE-ACROSS-STATUS: status/vcs edits keep hash valid; mutations edits fail."""
    stage1 = {
        "type": "delta/mutation",
        "id": "DLT-2026-1042-ADD-LOCK-A1B2",
        "status": "in_review",
        "vcs": {"branch": "factory/tkt-1042", "base_commit": "1111111"},
        "mutations": [
            {
                "operation": "modify",
                "target": "CMP-DELTA-ENGINE",
                "expect": {"body": {"contains": "allocated   ID"}},
            }
        ],
    }
    approved_hash = compute_contract_hash(stage1)

    stage2_valid = {
        **stage1,
        "status": "applied",
        "vcs": {"branch": "factory/tkt-1042", "base_commit": "2222222"},
        "mutations": [
            {
                "expect": {"body": {"contains": "allocated ID"}},
                "target": "CMP-DELTA-ENGINE",
                "operation": "modify",
            }
        ],
    }
    assert verify_contract_hash(stage2_valid, approved_hash.upper()) is True

    stage2_tampered = {
        **stage2_valid,
        "mutations": [
            {
                "operation": "modify",
                "target": "CMP-OTHER",
                "expect": {"body": {"contains": "allocated ID"}},
            }
        ],
    }
    assert verify_contract_hash(stage2_tampered, approved_hash) is False

    # Missing section stays deterministic and non-colliding with explicit empty list
    without_expect = {"mutations": []}
    with_expect = {"mutations": [], "expect": {"body": {"contains": "x"}}}
    assert compute_contract_hash(without_expect) != compute_contract_hash(with_expect)

    # Non-finite floats must fail closed instead of colliding with null under orjson
    for bad_float in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="Non-finite"):
            compute_contract_hash({"expect": {"value": bad_float}})
