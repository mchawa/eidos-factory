---
type: product/policy
id: POL-ZERO-LLM-SDKS
title: "Zero LLM SDK Dependencies in Control Plane"
status: active
category: architectural
severity: blocking
invariants:
  - id: INV-POL-ZERO-LLM-SDKS
    rule: "The eidos-factory control plane package must never depend on generative LLM SDKs or AI gateway libraries; model execution belongs solely to spawned headless ACP worker subprocesses."
    test_binding: "tests/test_policy_zero_llm_sdks.py::test_pyproject_contains_zero_llm_sdk_dependencies"
---
# Policy: Zero LLM SDK Dependencies in Control Plane

Inspired by Eidos's `POL-ZERO-AI-CALL-DEPENDENCY`, the control plane coordinates deterministic workflows, locks, hashes, and forge writes without coupling Python runtime dependencies to any LLM provider SDK or proxy framework. All model calls execute strictly inside isolated ACP worker subprocesses.
