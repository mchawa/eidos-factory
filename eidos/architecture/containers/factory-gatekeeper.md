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
Core verification layer executed outside agent sandboxes. Provides canonical SHA-256 contract hashing for Option 1 single-PR SpecDelta approvals, deterministic protected-path verification on emitted `patch.diff` artifacts, and out-of-repo holdout scenario execution (`run_holdout_suite`).

## Public Surface
- `DEFAULT_HASH_SECTIONS`
- `compute_contract_hash`
- `verify_contract_hash`
- `HoldoutSuiteResult`
- `run_holdout_suite`
- `extract_patch_paths`
- `find_protected_path_violations`
- `SpecApprovalError`
- `SpecApprovalCheckResult`
- `parse_spec_delta_frontmatter`
- `compute_delta_contract_hash`
- `evaluate_spec_approval`
- `extract_delta_mutations`
