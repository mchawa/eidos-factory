---
type: agent/memory
id: MEM-KEEP-WORKFLOWS-INIT-PY-LAZY-FOR-975F
title: Keep worker/__init__.py lazy for Temporal SandboxedWorkflowRunner
category: project
status: archived
summary: Keep worker/__init__.py free of top-level I/O imports via PEP 562 __getattr__ so Temporal SandboxedWorkflowRunner loads workflow modules without sandbox violations.
targets:
  entities:
    - CNT-FACTORY-WORKFLOWS
  paths:
    - apps/worker/src/worker/__init__.py
verified_at: "2026-12-26"
verified_commit: 1d53bf6d1ea20c01b69d340abf03c49fc8477188
---
# Memory: Keep worker/__init__.py lazy for Temporal SandboxedWorkflowRunner

## Guidance

Keep apps/worker/src/worker/__init__.py free of top-level I/O imports via PEP 562 __getattr__ so Temporal SandboxedWorkflowRunner loads workflow modules without sandbox violations.

## Why

Temporal's SandboxedWorkflowRunner imports the parent package worker when loading SinglePRTicketWorkflow, DeltaArchiveWorkflow, or WaveMergeWorkflow; eager imports of non-deterministic I/O modules trigger RestrictedWorkflowAccessError at worker startup.
