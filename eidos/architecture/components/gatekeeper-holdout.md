---
type: tech/component
id: CMP-GATEKEEPER-HOLDOUT
title: "Out-of-Repo Holdout Verification Gate"
container: CNT-FACTORY-GATEKEEPER
status: active
source_path: "src/eidos_factory/gatekeeper/holdout.py"
domain: DOM-GOVERNANCE
---
# Component: Out-of-Repo Holdout Verification Gate

## Responsibility
Executes an external holdout verification command strictly outside the builder's `workspace_dir` (`shell=False`), stripping ambient forge tokens, database DSNs, and model API keys before running scenarios.

## Public Surface
- `HoldoutSuiteResult`
- `run_holdout_suite`
