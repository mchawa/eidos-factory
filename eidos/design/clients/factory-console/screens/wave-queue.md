---
type: design/screen
id: SCR-WAVE-QUEUE
title: "Wave Merge Queue & Bisection"
status: active
version: "0.1.0"
route: "/waves"
states:
  - name: empty
    description: "No recorded wave_batches yet."
  - name: active
    description: "Displays active and historical wave_batches with member ticket pills and an interactive binary-bisection tree visualization for WaveBisectCoordinator splits."
---
# Screen: Wave Merge Queue & Bisection

Monitors batched wave merges (`assembling`, `testing`, `bisecting`, `merged`, `aborted`) and illustrates how `WaveBisectCoordinator` isolates failing culprit tickets without stalling healthy PRs.
