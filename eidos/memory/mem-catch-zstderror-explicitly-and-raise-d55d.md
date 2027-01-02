---
type: agent/memory
id: MEM-CATCH-ZSTDERROR-EXPLICITLY-AND-RAISE-D55D
title: Catch ZstdError explicitly and raise asyncio StreamReader limit for stdio workers
category: feedback
status: active
summary: "In Python 3.14, compression.zstd.ZstdError subclasses Exception directly (not OSError or ValueError), so fail-open zstd readers must explicitly catch zstd.ZstdError."
targets:
  entities:
    - CMP-EMBED-POOL
    - CMP-INDEXER-PIPELINE
  paths:
    - apps/svc-embed/src/svc_embed/services/pool.py
    - apps/worker-indexer/src/worker_indexer/services/builder.py
verified_at: "2027-01-02"
verified_commit: 8e5c99886ffc21f60dbf3931cee58d4ec0f51cbe
---
# Memory: Catch ZstdError explicitly and raise asyncio StreamReader limit for stdio workers

## Guidance

In Python 3.14, compression.zstd.ZstdError subclasses Exception directly (not OSError or ValueError), so fail-open zstd readers must explicitly catch zstd.ZstdError. For persistent stdio JSON-lines subprocesses (such as EmbeddingWorkerPool spawning python -m svc_embed.services.harrier), pass an explicit limit (e.g. 4 MiB) to asyncio.create_subprocess_exec instead of the 64 KiB StreamReader default and continuously drain stderr in a bounded background task so >64 KiB responses or verbose stderr cannot raise ValueError or deadlock the worker.

## Why

Adversarial audit of DLT-2026-014 caught both traps: corrupt zstd snapshot payloads escaped OSError/ValueError fail-open handlers, and 16x1024-dim base64 embedding JSON lines exceeded asyncio's default 64 KiB StreamReader limit.
