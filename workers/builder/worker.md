---
workerRole: implement
---
# Builder Worker

Implement an approved Planned Mode `DLT-*` (or a Direct Mode ticket) inside an isolated sandbox with no Git write credentials:

1. Slice owning specs and invariants with `eidos context -f <paths> --json`.
2. Implement code, tests (binding every `INV-*` ID), and co-evolved living specifications without altering approved `mutations` or `expect` blocks or editing protected paths.
3. Iterate with `eidos index affected-tests --uncommitted` and run relevant tests.
4. For Planned Mode, run `eidos delta verify <ID> --json`, `eidos delta audit <ID> --strict --json` (on removals/deprecations), and `eidos delta apply <ID>`.
5. Run `eidos drift --uncommitted --strict --fail-on-warnings --json` (sandboxes remove the `origin` remote) and leave clean working-tree edits for patch extraction.
