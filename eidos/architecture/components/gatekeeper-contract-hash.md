---
type: tech/component
id: CMP-GATEKEEPER-CONTRACT-HASH
title: "Canonical SpecDelta Contract Hasher"
container: CNT-FACTORY-GATEKEEPER
status: active
source_path: "packages/factory-core/src/eidos_factory/gatekeeper/contract_hash.py"
domain: DOM-GOVERNANCE
---
# Component: Canonical SpecDelta Contract Hasher

## Responsibility
Computes and constant-time verifies deterministic SHA-256 digests over approved `SpecDelta` contract sections (`mutations`, `expect`) while preserving semantic string whitespace (normalizing CRLF/CR to LF only), rejecting non-string mapping keys, non-finite floats, and shared YAML alias containers, and ignoring lifecycle fields (`status`, `vcs`).

## Public Surface
- `DEFAULT_HASH_SECTIONS`
- `compute_contract_hash`
- `verify_contract_hash`
