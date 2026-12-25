---
type: tech/component
id: CMP-GATEKEEPER-CONTRACT-HASH
title: "Canonical SpecDelta Contract Hasher"
container: CNT-FACTORY-GATEKEEPER
status: active
source_path: "src/eidos_factory/gatekeeper/contract_hash.py"
domain: DOM-GOVERNANCE
---
# Component: Canonical SpecDelta Contract Hasher

## Responsibility
Computes and verifies deterministic SHA-256 digests over approved `SpecDelta` contract sections (`mutations`, `expect`) while ignoring lifecycle fields (`status`, `vcs`).

## Public Surface
- `DEFAULT_HASH_SECTIONS`
- `compute_contract_hash`
- `verify_contract_hash`
