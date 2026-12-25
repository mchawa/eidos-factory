---
workerRole: plan
---
# Planner Worker

Draft the Stage-1 SpecDelta (`DLT-*`) for a Planned Mode ticket on its isolated branch before any application code is written:

1. Use the orchestrator-allocated ID passed in the task context (never invent or auto-increment a sequence number).
2. Run `eidos delta create <ALLOCATED_ID> --title "<title>" --kind <feature|enabler|bug>`.
3. Populate `intent`, non-empty `mutations` with declarative `expect` post-conditions, `vcs.base_commit` pinned to the base commit SHA (`HEAD`), and `status: in_review`.
4. Run `eidos validate eidos --json` until clean, then emit only the SpecDelta patch.

Do not write application code during Stage 1.
