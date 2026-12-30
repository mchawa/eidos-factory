---
type: product/policy
id: POL-ZERO-LLM-SDKS
title: "Zero LLM & ML/ONNX SDK Dependencies in Workspace"
status: active
category: architectural
severity: blocking
invariants:
  - id: INV-POL-ZERO-LLM-SDKS
    rule: "Workspace pyproject.toml manifests, apps/web-console/package.json, uv.lock, and packages/*/src/ plus apps/*/src/ AST imports must contain zero LLM or ML/ONNX SDK dependencies (including openai, anthropic, huggingface-hub, onnxruntime, transformers, and tokenizers); Harrier ONNX runtime lives strictly inside the isolated /opt/eidos tool venv in apps/svc-embed/Dockerfile."
    test_binding: "tests/test_policy_zero_llm_sdks.py::test_pyproject_contains_zero_llm_sdk_dependencies"
---
# Policy: Zero LLM & ML/ONNX SDK Dependencies in Workspace

Inspired by Eidos's `POL-ZERO-AI-CALL-DEPENDENCY`, `eidos-factory` stays completely free of generative LLM SDKs, AI gateway frameworks, and heavy ML/ONNX Python dependencies across all workspace `pyproject.toml` files, `apps/web-console/package.json`, `uv.lock`, and source AST imports. Deterministic Harrier ONNX embeddings execute strictly inside the isolated `/opt/eidos` tool virtual environment installed in `apps/svc-embed/Dockerfile` (`eidos-ai[semantic]==1.4.0`), driven over a secret-stripped stdio JSON-lines worker pool by `svc-embed`.
