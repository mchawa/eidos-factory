---
type: tech/container
id: CNT-FACTORY-CONTRACTS
title: "Shared Workflow & Index Contracts"
status: active
container_type: library
runtime: "Python 3.14 (stdlib only)"
source_path: "packages/factory-core/src/factory_core/contracts"
domain: DOM-ORCHESTRATION
tier: core

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-CONTRACTS-TEMPORALIO-FREE
    title: "Keep Shared Workflow Contracts Free of temporalio Imports"
    decision: "Define wire-compatible Temporal workflow DTOs, registered workflow/signal string names (SINGLE_PR_WORKFLOW_NAME, DELTA_ARCHIVE_WORKFLOW_NAME, WAVE_MERGE_WORKFLOW_NAME, APPROVE_SPEC_SIGNAL_NAME), queue helpers, and index protocols in factory_core.contracts using only the Python standard library; keep build_retry_policy inside worker.workflows.single_pr."
    rationale: "Decouples intake, console-api, index-service, and worker from one another without pulling temporalio into factory-core or index-service, and remains safe to import inside Temporal SandboxedWorkflowRunner."
    rejected_alternatives:
      - option: "Have intake and console-api depend on eidos-factory-worker"
        reason_rejected: "Creates peer-service coupling and inflates service Docker images with executor/sandbox code."
      - option: "Move build_retry_policy into factory_core"
        reason_rejected: "Requires importing temporalio.common.RetryPolicy inside factory-core and index-service."
---
# Container: Shared Workflow & Index Contracts

## Architectural Boundary
Owns cross-service wire contracts shared across `intake`, `console_api`, `index_service`, and `worker`: immutable Temporal workflow/signal DTOs (`TicketWorkflowInput`, `SpecApprovalSignal`, `TicketWorkflowResult`, `DeltaArchiveInput`, `WaveMergeInput`, etc.), registered workflow/signal name constants (`SINGLE_PR_WORKFLOW_NAME`, `DELTA_ARCHIVE_WORKFLOW_NAME`, `WAVE_MERGE_WORKFLOW_NAME`, `APPROVE_SPEC_SIGNAL_NAME`), `provider_task_queue`, and index types (`ContextTier`, `BlastConfidence`, `IndexServiceError`, `IndexBlastRadiusProtocol`).

Explicitly excludes `temporalio` runtime imports (such as `build_retry_policy`), HTTP transport clients, and service implementations.

## Internal Structure & Key Mechanisms
- `workflows.py`: stdlib-only dataclasses, literal enums, workflow/signal name constants, and `provider_task_queue` (with optional `domain_tag`, `labels`, and immutable tuple `agent_overrides` on `TicketWorkflowInput`, plus `ResolvedMcpSpec`, `ResolvedAgentSpec`, and `TriageOutcome`).
- `index.py`: shared `ContextTier`, `BlastConfidence`, `IndexServiceError`, `IndexBlastRadiusProtocol`, and `validate_index_service_url`.
- `mcp.py`: HTTP-only MCP transport/risk types and fail-closed `validate_mcp_url` / `validate_clone_url` SSRF guards.
- `__init__.py`: curated re-export barrel for callers.

## Public Surface
- `SINGLE_PR_WORKFLOW_NAME`
- `DELTA_ARCHIVE_WORKFLOW_NAME`
- `WAVE_MERGE_WORKFLOW_NAME`
- `APPROVE_SPEC_SIGNAL_NAME`
- `provider_task_queue`
- `WorkflowMode`
- `WorkflowStatus`
- `WaveMergeState`
- `TicketWorkflowInput`
- `ResolvedMcpSpec`
- `ResolvedAgentSpec`
- `TriageOutcome`
- `SpecApprovalSignal`
- `DraftSpecPlan`
- `LockAttemptResult`
- `BuildVerifyOutcome`
- `ReviewOutcome`
- `PublishOutcome`
- `TicketWorkflowResult`
- `DeltaArchiveInput`
- `DeltaArchiveResult`
- `WaveMergeInput`
- `WaveCandidateSelection`
- `WaveMergeOutcome`
- `ContextTier`
- `BlastConfidence`
- `IndexServiceError`
- `IndexBlastRadiusProtocol`
- `validate_index_service_url`
- `McpTransport`
- `McpRiskLevel`
- `VALID_MCP_TRANSPORTS`
- `VALID_MCP_RISK_LEVELS`
- `validate_mcp_url`
- `validate_clone_url`

## Quality Attributes & Operational Policies
- **Zero transitive SDK overhead**: stdlib-only imports guarantee `factory-core` and `index-service` never pull in `temporalio`.
- **Temporal sandbox determinism**: imported safely inside `SandboxedWorkflowRunner`.
- **Enforced boundary**: verified continuously by `tests/test_no_cross_service_imports.py` (`INV-ARCH-NO-CROSS-SERVICE-IMPORTS`).
