---
type: agent/memory
id: MEM-KEEP-ORIGIN-ONLY-ON-CONTROL-PLANE-2889
title: Keep origin only on control-plane dynamic wave merges
category: feedback
status: archived
summary: clone_remote_repo_isolated strips origin by default so agent sandboxes never see remote URLs; pass keep_origin=True strictly in control-plane execute_wave_merge alongside fetch_remote=True and http.followRedirects=false.
targets:
  entities:
    - CMP-WORKFLOW-STAGE-EXECUTOR
  paths:
    - apps/worker/src/worker/services/sandboxes.py
verified_at: "2026-12-26"
verified_commit: 7316df78c603e61a754882df4db0fbf50c28d002
---
# Memory: Keep origin only on control-plane dynamic wave merges

## Guidance

clone_remote_repo_isolated strips origin by default so agent sandboxes never see remote URLs; pass keep_origin=True strictly in control-plane execute_wave_merge alongside fetch_remote=True and http.followRedirects=false.

## Why

Shallow single-branch clones with origin stripped cannot resolve ticket branches inside GitWaveMergeDriver.
