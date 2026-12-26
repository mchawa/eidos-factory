---
type: tech/component
id: CMP-GATEKEEPER-PROTECTED-PATHS
title: "Protected Path Patch Verifier"
container: CNT-FACTORY-GATEKEEPER
status: active
source_path: "packages/factory-core/src/eidos_factory/gatekeeper/protected_paths.py"
domain: DOM-GOVERNANCE
---
# Component: Protected Path Patch Verifier

## Responsibility
Statefully parses unified Git diff headers (`extract_patch_paths`) while skipping hunk body lines, decoding Git C-quoted octal escapes, parsing `rename`/`copy` headers and tab-delimited timestamps, flagging mode `120000` symlink entries (`extract_patch_symlink_paths`), and evaluating touched paths against case-insensitive recursive `x-eidos.protected_paths` globs (`find_protected_path_violations`), failing closed on traversal, dot-only, or absolute paths.

## Public Surface
- `extract_patch_paths`
- `extract_patch_symlink_paths`
- `find_protected_path_violations`
