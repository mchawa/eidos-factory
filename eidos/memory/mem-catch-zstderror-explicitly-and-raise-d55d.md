---
type: agent/memory
id: MEM-CATCH-ZSTDERROR-EXPLICITLY-AND-RAISE-D55D
title: Catch ZstdError explicitly and raise asyncio StreamReader limit for stdio workers
category: feedback
status: active
summary: "In Python 3.14, compression.zstd.ZstdError subclasses Exception directly (not OSError or ValueError), so fail-open zstd readers must explicitly catch zstd.ZstdError."
targets:
  entities:
    - CMP-INDEX-EMBEDDING-SERVER
    - CMP-RUNNER-LOCAL-DOCKER
  paths:
    - apps/index-service/src/index_service/services/embeddings.py
    - packages/factory-core/src/factory_core/runner/docker_runner.py
verified_at: "2026-12-26"
verified_commit: 67c4ddcd02efe21ca573afedb29069dfaad76d21
---
# Memory: Catch ZstdError explicitly and raise asyncio StreamReader limit for stdio workers

## Guidance

In Python 3.14, compression.zstd.ZstdError subclasses Exception directly (not OSError or ValueError), so fail-open zstd readers must explicitly catch zstd.ZstdError. For persistent stdio JSON-lines subprocesses (such as EmbeddingServer), pass an explicit limit (e.g. 4 MiB) to asyncio.create_subprocess_exec instead of the 64 KiB StreamReader default and continuously drain stderr in a bounded background task so >64 KiB responses or verbose stderr cannot raise ValueError or deadlock the worker.

## Why

Adversarial audit of DLT-2026-014 caught both traps: corrupt zstd snapshot payloads escaped OSError/ValueError fail-open handlers, and 16x1024-dim base64 embedding JSON lines exceeded asyncio's default 64 KiB StreamReader limit.
