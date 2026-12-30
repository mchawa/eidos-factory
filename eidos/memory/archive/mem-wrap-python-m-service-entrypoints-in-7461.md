---
type: agent/memory
id: MEM-WRAP-PYTHON-M-SERVICE-ENTRYPOINTS-IN-7461
title: Wrap python -m service entrypoints in typer.run
category: feedback
status: archived
summary: "Wrap serve_* callbacks reused in apps/*/__main__.py with typer.run(serve_*) instead of calling them directly, so --dry-run, --host, --port, and --help work."
targets:
  entities:
    - CNT-API-INDEX
    - CNT-SVC-EMBED
    - CNT-WORKER-INDEXER
  paths:
    - apps/api-index/src/api_index/__main__.py
    - apps/svc-embed/src/svc_embed/__main__.py
    - apps/worker-indexer/src/worker_indexer/__main__.py
verified_at: "2026-12-30"
verified_commit: 64ab986b7f3002846aed119d847e6a53d7301ccb
---
# Memory: Wrap python -m service entrypoints in typer.run

## Guidance

Wrap serve_* callbacks reused in apps/*/__main__.py with typer.run(serve_*) instead of calling them directly, because direct calls bypass sys.argv parsing and silently ignore --dry-run, --host, --port, and --help.

## Why

Audits caught direct serve_*() calls in all four apps/*/__main__.py modules silently ignoring CLI flags.
