---
type: product/capability
id: CAP-SANDBOXED-EXECUTION
title: "Sandboxed Harness Execution & Secret Isolation"
domain: DOM-GOVERNANCE
status: active
version: "0.1.0"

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
    - "CMP-ADAPTER-GOOSE"
    - "CMP-RUNNER-LOCAL-DOCKER"
    - "CMP-RUNNER-K8S"
    - "CMP-GATEKEEPER-PROTECTED-PATHS"
  contracts:
    - "CTR-FACTORY-CLI"
  invariants:
    - id: INV-ADAPTER-SECRET-ALLOWLIST
      rule: "GooseAdapter.build_env must forward only minimal safe base variables, GOOSE_* configuration, and the single request.api_key_env variable, rejecting forbidden forge/cloud credential keys in extra_env."
      test_binding: "packages/factory-core/tests/test_goose_adapter.py::test_build_env_forwards_only_allowed_secret"
    - id: INV-ADAPTER-NO-SHELL-INJECTION
      rule: "GooseAdapter must always construct argv lists and execute subprocesses with shell=False in both CLI and ACP stdio modes."
      test_binding: "packages/factory-core/tests/test_goose_adapter.py::test_goose_cli_command_and_acp_stdio_lifecycle"
    - id: INV-RUNNER-NO-SECRET-VALUES-IN-ARGV
      rule: "build_docker_command must never embed secret values in docker run argv, forwarding environment variables by key name only (-e KEY)."
      test_binding: "packages/factory-core/tests/test_docker_runner.py::test_docker_command_never_embeds_secret_values"
    - id: INV-K8S-SANDBOX-ISOLATION
      rule: "build_k8s_job_manifest must enforce non-root UID, readOnlyRootFilesystem, RuntimeDefault seccompProfile, dropped capabilities, single-provider secretKeyRef without envFrom, and reject control-plane Secret references."
      test_binding: "packages/factory-core/tests/test_k8s_runner.py::test_k8s_job_manifest_hardening_and_single_secret_ref"
    - id: INV-GATEKEEPER-PROTECTED-PATHS
      rule: "find_protected_path_violations must match recursive x-eidos.protected_paths globs against unified diff paths and fail closed on path traversal or absolute paths."
      test_binding: "packages/factory-core/tests/test_protected_paths.py::test_protected_paths_detects_violations_and_traversal"
---
# Capability: Sandboxed Harness Execution & Secret Isolation

## Job To Be Done (JTBD)
Run headless Goose coding sessions against isolated repository clones with least-privilege credentials (via local Docker or ephemeral Kubernetes Jobs with gVisor), extract verified unified patch artifacts, and reject unauthorized protected-path modifications outside the sandbox.
