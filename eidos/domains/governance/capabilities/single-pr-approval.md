---
type: product/capability
id: CAP-SINGLE-PR-APPROVAL
title: "Single-PR SpecDelta Approval Hashing"
domain: DOM-GOVERNANCE
status: active
version: "0.1.0"

business:
  personas:
    - eidos/personas/factory-operator.md
    - eidos/personas/autonomous-worker.md
  policies:
    - eidos/policies/zero-llm-sdks.md

technical:
  containers:
    - "CNT-FACTORY-GATEKEEPER"
  components:
    - "CMP-GATEKEEPER-CONTRACT-HASH"
  contracts: []
  invariants:
    - id: INV-CONTRACT-HASH-STABLE-ACROSS-STATUS
      rule: "compute_contract_hash must remain invariant across status, vcs, key ordering, and whitespace normalization while failing verify_contract_hash whenever approved mutations or expect clauses change."
      test_binding: "packages/factory-core/tests/test_contract_hash.py::test_contract_hash_ignores_status_and_vcs_and_detects_tampering"
---
# Capability: Single-PR SpecDelta Approval Hashing

## Job To Be Done (JTBD)
Allow maintainers to approve a Draft PR's `DLT-*` specification once inside the PR while guaranteeing Stage-2 implementation commits cannot silently alter the approved contract.
