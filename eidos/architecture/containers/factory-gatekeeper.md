---
type: tech/container
id: CNT-FACTORY-GATEKEEPER
title: "Deterministic Verification Gatekeeper"
status: active
container_type: library
runtime: "Python 3.11+"
source_path: "src/eidos_factory/gatekeeper"
domain: DOM-GOVERNANCE
tier: core

contracts:
  provides: []
  consumes: []
---
# Container: Deterministic Verification Gatekeeper

## Architectural Boundary
Core verification layer executed outside agent sandboxes. Phase 0 provides canonical SHA-256 contract hashing for Option 1 single-PR SpecDelta approvals; subsequent phases add protected-path checks and isolated `eidos` / test execution.

## Public Surface
- `DEFAULT_HASH_SECTIONS`
- `compute_contract_hash`
- `verify_contract_hash`
