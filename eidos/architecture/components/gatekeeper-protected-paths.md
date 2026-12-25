---
type: tech/component
id: CMP-GATEKEEPER-PROTECTED-PATHS
title: "Protected Path Patch Verifier"
container: CNT-FACTORY-GATEKEEPER
status: active
source_path: "src/eidos_factory/gatekeeper/protected_paths.py"
domain: DOM-GOVERNANCE
---
# Component: Protected Path Patch Verifier

## Responsibility
Parses unified Git diff headers (`extract_patch_paths`) and evaluates touched paths against `x-eidos.protected_paths` recursive glob rules (`find_protected_path_violations`), failing closed on path traversal or absolute paths.

## Public Surface
- `extract_patch_paths`
- `find_protected_path_violations`
