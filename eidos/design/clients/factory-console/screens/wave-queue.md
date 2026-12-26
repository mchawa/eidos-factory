---
type: design/screen
id: SCR-WAVE-QUEUE
title: "Wave Merge Queue & Bisection"
status: active
version: "0.2.0"
route: "/waves"
states:
  - name: empty
    description: "No recorded wave_batches yet."
  - name: active
    description: "Displays paginated active and historical wave_batches with member ticket pills, an interactive binary-bisection tree visualization for WaveBisectCoordinator splits, and an operator Trigger Wave Merge action dispatching WaveMergeWorkflow via POST /v1/waves/run."
---
# Screen: Wave Merge Queue & Bisection

Monitors batched wave merges (`assembling`, `testing`, `bisecting`, `merged`, `aborted`), lets operators trigger `WaveMergeWorkflow` runs for a repository via `POST /v1/waves/run` (disabled when the shared circuit breaker is open), and illustrates how `WaveBisectCoordinator` isolates failing culprit tickets without stalling healthy PRs.
