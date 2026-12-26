---
type: tech/container
id: CNT-FACTORY-GATEKEEPER
title: "Deterministic Verification Gatekeeper"
status: active
container_type: library
runtime: "Python 3.14"
source_path: "packages/factory-core/src/eidos_factory/gatekeeper"
domain: DOM-GOVERNANCE
tier: core

contracts:
  provides: []
  consumes: []
---
# Container: Deterministic Verification Gatekeeper

## Architectural Boundary
Core verification layer executed outside agent sandboxes. Provides canonical SHA-256 contract hashing for Option 1 single-PR SpecDelta approvals (preserving semantic whitespace and rejecting alias/non-string-key tampering), stateful protected-path and symlink verification on emitted `patch.diff` artifacts, and container-isolated out-of-repo holdout scenario execution (`run_holdout_suite`).

## Public Surface
- `DEFAULT_HASH_SECTIONS`
- `DockerHoldoutConfig`
- `HoldoutSuiteResult`
- `SpecApprovalCheckResult`
- `SpecApprovalError`
- `build_holdout_docker_command`
- `compute_contract_hash`
- `compute_delta_contract_hash`
- `evaluate_spec_approval`
- `extract_delta_mutations`
- `extract_patch_paths`
- `extract_patch_symlink_paths`
- `find_protected_path_violations`
- `parse_spec_delta_frontmatter`
- `run_holdout_suite`
- `verify_contract_hash`
