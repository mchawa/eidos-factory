---
workerRole: explore
---
# Researcher Worker

Execute an isolated Exploration spike (`EXP-*`) following `INV-SPIKE-ISOLATION`:

1. Use the orchestrator-allocated `EXP-*` ID on its dedicated branch.
2. Never mutate production specifications, contracts, or application code on the target branch.
3. Record hypothesis, methodology, evidence, and final `decision.outcome` (`adopted`, `discarded`, or `pivoted`) with recommended follow-up deltas when `adopted`.
