---
type: product/capability
id: CAP-SANDBOXED-EXECUTION
title: "Sandboxed Harness Execution & Secret Isolation"
domain: DOM-GOVERNANCE
status: active
version: "0.3.0"

business:
  personas:
    - eidos/personas/factory-operator.md
    - eidos/personas/autonomous-worker.md
  policies:
    - eidos/policies/zero-llm-sdks.md

technical:
  containers:
    - "CNT-FACTORY-ADAPTERS"
    - "CNT-FACTORY-RUNNER"
    - "CNT-FACTORY-GATEKEEPER"
    - "CNT-FACTORY-CLI"
  components:
    - "CMP-ADAPTER-PROTOCOL"
    - "CMP-ADAPTER-ACP"
    - "CMP-ADAPTER-GOOSE"
    - "CMP-ADAPTER-OPENCODE"
    - "CMP-ADAPTER-REGISTRY"
    - "CMP-RUNNER-LOCAL-DOCKER"
    - "CMP-RUNNER-K8S"
    - "CMP-GATEKEEPER-PROTECTED-PATHS"
  contracts:
    - "CTR-FACTORY-CLI"
  invariants:
    - id: INV-ADAPTER-SECRET-ALLOWLIST
      rule: "GooseAdapter and OpenCodeAdapter build_env must forward only minimal safe base variables, harness configuration, request.api_key_env, and declared MCP auth_token_env variables, rejecting FORBIDDEN_SANDBOX_ENV_KEYS/SUFFIXES."
      test_binding: "packages/factory-core/tests/test_goose_adapter.py::test_build_env_forwards_only_allowed_secret"
    - id: INV-ADAPTER-NO-SHELL-INJECTION
      rule: "GooseAdapter and OpenCodeAdapter must always construct argv lists and execute ACP stdio subprocesses with shell=False."
      test_binding: "packages/factory-core/tests/test_goose_adapter.py::test_goose_cli_command_and_acp_stdio_lifecycle"
    - id: INV-RUNNER-NO-SECRET-VALUES-IN-ARGV
      rule: "build_docker_command must never embed secret values in docker run argv, forwarding environment variables by key name only (-e KEY)."
      test_binding: "packages/factory-core/tests/test_docker_runner.py::test_docker_command_never_embeds_secret_values"
    - id: INV-K8S-SANDBOX-ISOLATION
      rule: "build_k8s_job_manifest must enforce non-root UID, readOnlyRootFilesystem, RuntimeDefault seccompProfile, dropped capabilities, declared active provider and MCP auth_token_env secretKeyRef mounts without envFrom, reject control-plane Secret references, and execute ACP via /opt/eidos/bin/eidos_acp_runner.py."
      test_binding: "packages/factory-core/tests/test_k8s_runner.py::test_k8s_job_manifest_hardening_and_single_secret_ref"
    - id: INV-GATEKEEPER-PROTECTED-PATHS
      rule: "find_protected_path_violations must match recursive x-eidos.protected_paths globs against unified diff paths and fail closed on path traversal or absolute paths."
      test_binding: "packages/factory-core/tests/test_protected_paths.py::test_protected_paths_detects_violations_and_traversal"
---
# Capability: Sandboxed Harness Execution & Secret Isolation

## Job To Be Done (JTBD)
Run ACP-only headless coding sessions via `GooseAdapter` and `OpenCodeAdapter` against isolated repository clones with least-privilege credentials (local Docker or ephemeral Kubernetes Jobs with gVisor and `/opt/eidos/bin/eidos_acp_runner.py`), forwarding only declared provider and MCP `auth_token_env` secrets, extracting verified unified patch artifacts, and rejecting unauthorized protected-path modifications outside the sandbox.
