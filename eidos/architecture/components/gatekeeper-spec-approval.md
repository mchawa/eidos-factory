---
type: tech/component
id: CMP-GATEKEEPER-SPEC-APPROVAL
title: "SpecDelta Approval Gate Evaluator"
container: CNT-FACTORY-GATEKEEPER
status: active
source_path: "packages/factory-core/src/eidos_factory/gatekeeper/spec_approval.py"
domain: DOM-GOVERNANCE
---
# Component: SpecDelta Approval Gate Evaluator

## Responsibility
Parses SpecDelta YAML frontmatter strictly (rejecting missing delimiters and duplicate keys via `load_unique_yaml_mapping`), computes canonical SHA-256 contract hashes, and verifies `approved_contract_hash` using constant-time comparison.

## Public Surface
- `SpecApprovalError`
- `SpecApprovalCheckResult`
- `parse_spec_delta_frontmatter`
- `compute_delta_contract_hash`
- `evaluate_spec_approval`
- `extract_delta_mutations`
