---
type: product/system
id: SYS-EIDOS-FACTORY
title: "Eidos Factory: High-Concurrency Software Factory Control Plane"
status: active
archetypes:
  - service
  - cli_tool

decisions:
  - id: DEC-SYS-SEPARATE-EXECUTION-PLANE
    title: "Separate Execution Plane From Deterministic Eidos Core"
    decision: "Implement scheduling, sandboxing, contract-hash approval, and forge brokering in the standalone eidos-factory repository, invoking eidos-ai strictly via CLI (--json) and Agent Skills."
    rationale: "Preserves eidos-ai's zero-AI-call invariant (POL-ZERO-AI-CALL-DEPENDENCY) and keeps living spec governance decoupled from orchestration runtimes."
    rejected_alternatives:
      - option: "Embed orchestration daemon inside mchawa/eidos"
        reason_rejected: "Couples the deterministic spec engine to LLM runtimes, API keys, and distributed infrastructure."
      - option: "Adopt an open-core software factory platform"
        reason_rejected: "Requires 100% permissive MIT/Apache-2.0 self-hosting without paid RBAC/enterprise tiers."
  - id: DEC-SYS-NO-AI-GATEWAY
    title: "Direct Provider API Keys Without an AI Gateway"
    decision: "Configure worker models and environment-referenced provider API keys directly per role, enforcing rate-limit safety via orchestrator-side semaphores, backoff, and timeouts."
    rationale: "Keeps the self-hosted deployment surface minimal without operating a separate proxy service."
    rejected_alternatives:
      - option: "Deploy LiteLLM or Agent Router proxy"
        reason_rejected: "Explicit non-goal for this project; adds operational components not required for the initial architecture."
---
# System: Eidos Factory

## System Vision & Scope

`eidos-factory` is an open-source (MIT), high-concurrency software factory control plane built around [Eidos](https://github.com/mchawa/eidos) living specifications, declarative SpecDeltas (`DLT-*`), and deterministic drift gates. See [`docs/design.md`](../docs/design.md) for the full architecture blueprint.

## Operating Envelope & Non-Goals

- **Deployment & Trust Boundary**: Self-hosted control plane targeting Kubernetes with gVisor-isolated (`runsc`) singleton worker pods and PostgreSQL operational state. Agent sandboxes never receive Git push/merge tokens.
- **Scale Target**: Designed to ramp from single-ticket local validation to 1,000+ parallel issues using blast-radius conflict locks, central ID allocation, and batched wave merge queues.
- **Explicit Non-Goals**: No AI gateway proxy (`DEC-SYS-NO-AI-GATEWAY`), no LLM SDK dependencies in the control plane (`POL-ZERO-LLM-SDKS`), no mutable queue state inside Eidos YAML schemas, no CI-native workflow orchestration at 1,000+ scale, and no modifications to `eidos-ai` core.

## Technical Profile

- **Languages & Frameworks**: Python 3.11+ (`uv`, Typer, Rich, Pydantic v2, PyYAML), PostgreSQL DDL migrations, Open Factory Spec v0.1 (`factory.yaml`)
- **Governance**: Eidos living specifications (`eidos/`), Git-native verification (`eidos validate`, `eidos drift`)
- **Target Execution Stack**: Temporal (or Hatchet), Kubernetes + `kubernetes-sigs/agent-sandbox` + gVisor, headless ACP / CLI coding agents
