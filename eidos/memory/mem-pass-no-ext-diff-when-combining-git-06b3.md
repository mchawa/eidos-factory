---
type: agent/memory
id: MEM-PASS-NO-EXT-DIFF-WHEN-COMBINING-GIT-06B3
title: Pass --no-ext-diff when combining git diff with _SAFE_GIT_CONFIG_FLAGS
category: feedback
status: active
summary: Always pass --no-ext-diff on git diff calls that include _SAFE_GIT_CONFIG_FLAGS because -c diff.external= causes git to invoke an empty external diff command and fail.
targets:
  entities:
    - CMP-RUNNER-K8S
    - CMP-RUNNER-LOCAL-DOCKER
    - CNT-FACTORY-RUNNER
  paths:
    - packages/factory-core/src/eidos_factory/runner/k8s_runner.py
    - packages/factory-core/src/eidos_factory/runner/docker_runner.py
verified_at: "2026-12-25"
verified_commit: 21790ce26b9fb1450b34fa45ddc12bacdb07ed23
---
# Memory: Pass --no-ext-diff when combining git diff with _SAFE_GIT_CONFIG_FLAGS

## Guidance

Whenever constructing a git diff invocation with _SAFE_GIT_CONFIG_FLAGS (which sets -c diff.external= to block repo-local diff drivers), include --no-ext-diff right after diff so git uses its built-in patch generator instead of attempting to execute an empty external command.

## Why

During DLT-2026-009, k8s_runner._extract_seed_state failed under git diff with -c diff.external= until --no-ext-diff was passed explicitly.
