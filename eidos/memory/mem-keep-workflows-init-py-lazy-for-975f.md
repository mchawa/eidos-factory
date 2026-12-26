---
type: agent/memory
id: MEM-KEEP-WORKFLOWS-INIT-PY-LAZY-FOR-975F
title: Keep workflows/__init__.py lazy for Temporal SandboxedWorkflowRunner
category: project
status: active
summary: Keep workflows/__init__.py free of top-level I/O imports via PEP 562 __getattr__ so Temporal SandboxedWorkflowRunner loads workflow modules without sandbox violations.
targets:
  entities:
    - CNT-FACTORY-WORKFLOWS
  paths:
    - apps/worker/src/eidos_factory/workflows/__init__.py
verified_at: "2026-12-25"
verified_commit: 21790ce26b9fb1450b34fa45ddc12bacdb07ed23
---
# Memory: Keep workflows/__init__.py lazy for Temporal SandboxedWorkflowRunner

## Guidance

Never eagerly import executor.py, worker.py, subprocess, httpx, sqlalchemy, or runner modules at top level in apps/worker/src/eidos_factory/workflows/__init__.py. Export workflow classes directly and expose activity/executor/runner helpers through _LAZY_EXPORTS and PEP 562 __getattr__ (with TYPE_CHECKING imports for ty).

## Why

Temporal's SandboxedWorkflowRunner imports the parent package eidos_factory.workflows when loading SinglePRTicketWorkflow or DeltaArchiveWorkflow; eager imports of non-deterministic I/O modules trigger RestrictedWorkflowAccessError at worker startup.
