"""Tests for Option 1 SpecDelta approval frontmatter parsing and verification."""

from __future__ import annotations

import pytest

from eidos_factory.gatekeeper import (
    SpecApprovalError,
    compute_delta_contract_hash,
    evaluate_spec_approval,
    extract_delta_mutations,
    parse_spec_delta_frontmatter,
)

BASE_DELTA = """---
type: delta/mutation
id: DLT-2026-001
status: in_review
vcs:
  branch: factory/ticket-1
  base_commit: aaa111
mutations:
  - operation: add
    target: CMP-ALPHA
    expect:
      frontmatter:
        source_path: src/alpha.py
---
# SpecDelta
"""

APPLIED_REBASED_DELTA = (
    "\ufeff---  \n"
    "type: delta/mutation\n"
    "id: DLT-2026-001\n"
    "status: applied\n"
    "vcs:\n"
    "  branch: factory/ticket-1\n"
    "  base_commit: bbb222\n"
    "mutations:\n"
    "  - operation: add\n"
    "    target: CMP-ALPHA\n"
    "    expect:\n"
    "      frontmatter:\n"
    "        source_path:   src/alpha.py\n"
    "---  \n"
    "# SpecDelta (applied)\n"
)

TAMPERED_DELTA = BASE_DELTA.replace("src/alpha.py", "src/evil.py")
SWAPPED_ID_DELTA = BASE_DELTA.replace("DLT-2026-001", "DLT-2026-999")


def test_spec_approval_allows_status_rebase_and_fails_closed() -> None:
    """Verify INV-APPROVAL-HASH-FAIL-CLOSED: fail closed on tampering/malformed docs, allow status+vcs shifts."""
    approved_hash = compute_delta_contract_hash(BASE_DELTA)

    ok = evaluate_spec_approval(APPLIED_REBASED_DELTA, approved_hash, base_delta_md=BASE_DELTA)
    assert ok.approved is True
    assert ok.actual_hash == approved_hash

    tampered = evaluate_spec_approval(TAMPERED_DELTA, approved_hash, base_delta_md=BASE_DELTA)
    assert tampered.approved is False
    assert "mismatch" in tampered.reason.lower()

    # Swapping SpecDelta id must fail closed even if mutations are unchanged.
    swapped_id = evaluate_spec_approval(SWAPPED_ID_DELTA, approved_hash, base_delta_md=BASE_DELTA)
    assert swapped_id.approved is False

    bad_base = evaluate_spec_approval(BASE_DELTA, approved_hash, base_delta_md=TAMPERED_DELTA)
    assert bad_base.approved is False
    assert "base" in bad_base.reason.lower()

    bad_hash = evaluate_spec_approval(BASE_DELTA, "not-a-sha")
    assert bad_hash.approved is False

    with pytest.raises(SpecApprovalError, match="mutations"):
        compute_delta_contract_hash(BASE_DELTA, sections=("expect",))

    # Missing delimiters, duplicate keys, empty/null mutations, non-string keys, YAML aliases, and merge keys fail closed.
    for broken in (
        "# no frontmatter\n",
        "---\ntype: delta/mutation\n",
        "---\nmutations: []\nmutations: []\n---\n",
        "---\ntype: delta/mutation\n---\n",
        "---\ntype: delta/mutation\nmutations: []\n---\n",
        "---\ntype: delta/mutation\nmutations: null\n---\n",
        "---\nmutations:\n  - operation: add\n    target: CMP-A\n    expect:\n      1: safe\n      '1': evil\n---\n",
        "---\nbase: &b\n  operation: add\n  target: CMP-A\nmutations:\n  - *b\n  - *b\n---\n",
        "---\nbase: &b\n  operation: add\n  target: CMP-A\nmutations:\n  - <<: *b\n    target: CMP-B\n---\n",
    ):
        res = evaluate_spec_approval(broken, approved_hash)
        assert res.approved is False
        res_base = evaluate_spec_approval(BASE_DELTA, approved_hash, base_delta_md=broken)
        assert res_base.approved is False

    fm = parse_spec_delta_frontmatter(BASE_DELTA)
    mutations = extract_delta_mutations(fm)
    assert len(mutations) == 1
    assert mutations[0]["target"] == "CMP-ALPHA"

    with pytest.raises(SpecApprovalError):
        extract_delta_mutations({"mutations": "not-a-list"})
    with pytest.raises(SpecApprovalError):
        extract_delta_mutations({"mutations": []})
    with pytest.raises(SpecApprovalError):
        extract_delta_mutations({"mutations": ["bad-item"]})
