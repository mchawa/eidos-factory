---
type: agent/memory
id: MEM-WRAP-PYTHON-M-SERVICE-ENTRYPOINTS-IN-7461
title: Wrap python -m service entrypoints in typer.run
category: feedback
status: active
summary: "Wrap serve_* callbacks reused in apps/*/__main__.py with typer.run(serve_*) instead of calling them directly, so --dry-run, --host, --port, and --help work."
targets:
  entities:
    - CNT-FACTORY-CONSOLE-API
    - CNT-FACTORY-INDEX-SERVICE
    - CNT-FACTORY-INTAKE
    - CNT-FACTORY-WORKFLOWS
  paths:
    - apps/worker/src/worker/__main__.py
    - apps/intake/src/intake/__main__.py
    - apps/index-service/src/index_service/__main__.py
    - apps/console-api/src/console_api/__main__.py
verified_at: "2026-12-26"
verified_commit: 7316df78c603e61a754882df4db0fbf50c28d002
---
# Memory: Wrap python -m service entrypoints in typer.run

## Guidance

Wrap serve_* callbacks reused in apps/*/__main__.py with typer.run(serve_*) instead of calling them directly, because direct calls bypass sys.argv parsing and silently ignore --dry-run, --host, --port, and --help.

## Why

Audits caught direct serve_*() calls in all four apps/*/__main__.py modules silently ignoring CLI flags.
