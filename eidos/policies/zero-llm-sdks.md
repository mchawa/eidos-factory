---
type: product/policy
id: POL-ZERO-LLM-SDKS
title: "Zero LLM SDKs & Isolated ONNX Runtime Policy"
status: active
category: architectural
severity: blocking
invariants:
  - id: INV-POL-ZERO-LLM-SDKS
    rule: "Workspace pyproject.toml manifests, apps/web-console/package.json, uv.lock, apps/web-console/pnpm-lock.yaml, packages/*/src/ plus apps/*/src/ Python AST imports, and apps/web-console/app/**/*.{ts,tsx} plus server.mjs imports must contain zero LLM SDK dependencies (including openai, anthropic, langchain, litellm, and AI gateway SDKs), and ML/ONNX/HF dependencies must stay strictly isolated to apps/svc-embed (direct onnxruntime, tokenizers, and numpy, plus transitive huggingface-hub), with zero ML/ONNX/HF packages reachable from factory-core, api-index, worker-indexer, or web-console."
    test_binding: "tests/test_policy_zero_llm_sdks.py::test_pyproject_contains_zero_llm_sdk_dependencies"
---
# Policy: Zero LLM SDKs & Isolated ONNX Runtime Policy

Inspired by Eidos's `POL-ZERO-AI-CALL-DEPENDENCY`, `eidos-factory` stays completely free of generative LLM SDKs and AI gateway frameworks across all workspace `pyproject.toml` files, `apps/web-console/package.json`, `uv.lock`, `apps/web-console/pnpm-lock.yaml`, Python `src/` AST imports, and `apps/web-console` TypeScript/JavaScript imports. Deterministic local Harrier ONNX inference runs directly inside `apps/svc-embed` (`onnxruntime`, `tokenizers`, and `numpy` declared strictly in `apps/svc-embed/pyproject.toml`, with transitive `huggingface-hub` never imported directly or reachable from any other service), driven over a secret-stripped stdio JSON-lines worker pool (`python -m svc_embed.services.harrier`). Optional model-agnostic OpenAI-compatible HTTP upstream embedding (`EMBED_BACKEND=openai_compat` in `apps/svc-embed/src/svc_embed/services/openai_compat.py`) is implemented strictly over `httpx`, `orjson`, and Python stdlib with zero LLM SDK packages (`openai`, `anthropic`, `google-genai`, `litellm`, etc. remain strictly forbidden everywhere, including `apps/svc-embed`). `factory-core`, `api-index`, `worker-indexer`, and `web-console` remain 100% free of ML, ONNX, and Hugging Face packages.
