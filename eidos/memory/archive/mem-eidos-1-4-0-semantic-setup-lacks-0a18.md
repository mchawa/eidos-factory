---
type: agent/memory
id: MEM-EIDOS-1-4-0-SEMANTIC-SETUP-LACKS-0A18
title: eidos 1.4.0 semantic setup lacks --model-dir and ignores EIDOS_SEMANTIC_MODEL_DIR
category: reference
status: archived
summary: Use eidos index semantic setup --model <variant> --path <eidos_dir> --json and read model_dir from JSON output.
targets:
  entities:
    - CMP-EMBED-POOL
  paths:
    - apps/svc-embed/src/svc_embed/services/model_seed.py
verified_at: "2027-01-01"
verified_commit: db145884925d3a95a7ad8b8773f9af3eb4b3dc4b
---
# Memory: eidos 1.4.0 semantic setup lacks --model-dir and ignores EIDOS_SEMANTIC_MODEL_DIR

## Guidance

In eidos-ai==1.4.0, 'eidos index semantic setup' does not accept --model-dir and resolve_semantic_model_dir() ignores EIDOS_SEMANTIC_MODEL_DIR. Pass --path \<staging_eidos_dir> --json (outside a Git root so it writes under \<staging_eidos_dir>/.cache/models/harrier-oss-v1-0.6b) and read payload['model_dir'] from stdout.

## Why

Issue #5 originally suggested 'eidos index semantic setup --model-dir'; inspecting eidos-ai==1.4.0 revealed only --model/-m, --force/-f, --path/-p, and --json exist, and resolve_semantic_model_dir walks up to any enclosing Git root.

## Archive Note

Retired: svc-embed now downloads Harrier ONNX artifacts directly over httpx in model_seed.py without calling eidos index semantic setup.
