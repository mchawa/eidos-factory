---
type: delta/mutation
id: DLT-2026-007-HARDEN-SANDBOX-7279
title: "Harden Sandbox Isolation, Gatekeeper Integrity, and Forge Approval Auth"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate container-to-host Git RCE, unsandboxed host holdout execution, unprivileged webhook approvals, protected-path/contract-hash bypasses, secret-env forwarding leaks, YAML alias/merge-key attacks, and Goose ACP stdio deadlocks."
mutations:
  - operation: modify
    target: CMP-RUNNER-LOCAL-DOCKER
    details: "Isolate host git diffing from sandbox-writable .git/, forward container env via 0600 --env-file, enforce --read-only/--ipc=none/--memory-swap/--mount, wire Docker ACP stdio, and redact persisted logs."
    expect:
      body:
        contains:
          - "--env-file"
          - "--read-only"
  - operation: modify
    target: CMP-GATEKEEPER-HOLDOUT
    details: "Default holdout verification to hardened --network none --read-only Docker isolation with explicit opt-in host execution and isolated HOME."
    expect:
      body:
        contains:
          - "DockerHoldoutConfig"
          - "build_holdout_docker_command"
  - operation: modify
    target: CMP-GATEKEEPER-PROTECTED-PATHS
    details: "Replace line scanner with stateful diff parser supporting Git C-quoted octal escapes, copy headers, timestamps, hunk skipping, case-insensitive globs, and symlink detection."
    expect:
      body:
        contains:
          - "extract_patch_symlink_paths"
  - operation: modify
    target: CMP-GATEKEEPER-CONTRACT-HASH
    details: "Preserve semantic string whitespace (CRLF->LF only), reject non-string keys and shared alias containers, and compare hashes in constant time."
    expect:
      body:
        contains:
          - "constant-time"
  - operation: modify
    target: CNT-FACTORY-GATEKEEPER
    details: "Sync Public Surface with DockerHoldoutConfig, build_holdout_docker_command, and extract_patch_symlink_paths."
    expect:
      body:
        contains:
          - "DockerHoldoutConfig"
          - "extract_patch_symlink_paths"
  - operation: modify
    target: CMP-ADAPTER-GOOSE
    details: "Use selectors concurrent stdout/stderr drain, process-group kill, --text=<prompt>, GOOGLE_API_KEY alias, isolated HOME, and ACP toolCall.kind/stopReason checks."
    expect:
      body:
        contains:
          - "selectors"
          - "GOOGLE_API_KEY"
  - operation: modify
    target: CMP-FACTORY-CONFIG-LOADER
    details: "Enforce YAML size/depth/node budgets and reject YAML anchors/aliases, merge keys, and multi-document null streams under fastyaml-rs."
    expect:
      body:
        contains:
          - "fastyaml-rs"
          - "anchors/aliases"
  - operation: modify
    target: CMP-FACTORY-CONFIG-SCHEMA
    details: "Add unified sandbox env denylist helpers, require mutations in hashSections, add allowedApprovers, and enforce https:// apiBaseUrl."
    expect:
      body:
        contains:
          - "validate_sandbox_env_key"
          - "allowedApprovers"
  - operation: modify
    target: CMP-FORGE-BROKER-PROTOCOL
    details: "Strip and reject control chars in secret env vars, scrub multi-form secret encodings, add ForgeConfigurationError and has_unquoted_command_line, and canonicalize file paths."
    expect:
      body:
        contains:
          - "ForgeConfigurationError"
          - "has_unquoted_command_line"
  - operation: modify
    target: CMP-FORGE-BROKER-GITHUB
    details: "Enforce maintainer author_association, allowed_approvers, open PR state, non-bot check, fenced-code ignoring, and live head SHA lookup."
    expect:
      body:
        contains:
          - "author_association"
          - "get_pr_head_sha"
  - operation: modify
    target: CMP-FORGE-BROKER-GITLAB
    details: "Enforce open MR state, non-bot, anti-self-approval, allowed_approvers, fenced-code ignoring, and live head SHA lookup."
    expect:
      body:
        contains:
          - "anti-self-approval"
          - "get_pr_head_sha"
  - operation: modify
    target: CNT-FACTORY-CONFIG
    details: "Sync Public Surface with is_forbidden_sandbox_env_key and validate_sandbox_env_key."
    expect:
      body:
        contains:
          - "validate_sandbox_env_key"
  - operation: modify
    target: CNT-FACTORY-FORGE-BROKER
    details: "Sync Public Surface with ForgeConfigurationError and has_unquoted_command_line."
    expect:
      body:
        contains:
          - "ForgeConfigurationError"
          - "has_unquoted_command_line"
vcs:
  branch: main
  base_commit: a0a75a040bc5783135e63c5f6ee7f134ff32f3de
---
# SpecDelta: Harden Sandbox Isolation, Gatekeeper Integrity, and Forge Approval Auth

## Problem Statement
Close Batch 1 critical and high security findings from the deep review: container-to-host Git RCE, unsandboxed host holdout execution, unprivileged `/approve-spec` webhook approvals, protected-path bypasses, contract-hash whitespace collisions, trailing-newline token redaction bypass, secret env forwarding gaps, Goose ACP `stderr` deadlock, and YAML alias/merge-key attacks.

## Proposed Specification Changes
- Harden `CMP-RUNNER-LOCAL-DOCKER`, `CMP-GATEKEEPER-HOLDOUT`, `CMP-GATEKEEPER-PROTECTED-PATHS`, `CMP-GATEKEEPER-CONTRACT-HASH`, `CNT-FACTORY-GATEKEEPER`, `CMP-ADAPTER-GOOSE`, `CMP-FACTORY-CONFIG-LOADER`, `CMP-FACTORY-CONFIG-SCHEMA`, `CMP-FORGE-BROKER-PROTOCOL`, `CMP-FORGE-BROKER-GITHUB`, and `CMP-FORGE-BROKER-GITLAB`.
- Expand `factory.yaml` `protectedPaths` to guard governance, CI, worker prompts, runner specs, Dockerfiles, and K8s manifests.

## Implementation Plan
1. Harden YAML loading (`config/loader.py`), schema validators and unified sandbox env denylist (`config/schema.py`, `adapters/base.py`, `cli.py` body-only; no spec mutation).
2. Harden Gatekeeper modules (`contract_hash.py`, `spec_approval.py` body-only; no spec mutation, `protected_paths.py`, `holdout.py`).
3. Harden `GooseAdapter` (`adapters/goose.py`) and `LocalDockerRunner` (`runner/docker_runner.py`, `workflows/executor.py` body-only; no spec mutation).
4. Harden Forge Broker secret resolution/redaction and webhook authorization (`forge_broker/base.py`, `github.py`, `gitlab.py`, `intake/app.py` body-only; no spec mutation).
5. Add security regression tests, run `ruff`/`ty`/`pytest --cov`/`typos`/`eidos delta verify`/`eidos drift`, perform fresh adversarial audit, apply `DLT-2026-007`, and push.
