---
type: product/capability
id: CAP-HOSTED-FACTORY-RUNTIME
title: "Hosted Factory Runtime, Intake & Wave Merging"
domain: DOM-ORCHESTRATION
status: active
version: "0.4.0"

business:
  personas:
    - eidos/personas/factory-operator.md
    - eidos/personas/autonomous-worker.md
  policies:
    - eidos/policies/zero-llm-sdks.md

technical:
  containers:
    - "CNT-FACTORY-CONTRACTS"
    - "CNT-FACTORY-INTAKE"
    - "CNT-FACTORY-INDEX-SERVICE"
    - "CNT-FACTORY-SCHEDULER"
    - "CNT-FACTORY-WORKFLOWS"
  components:
    - "CMP-CORE-CONTRACTS"
    - "CMP-INTAKE-HTTP-APP"
    - "CMP-INDEX-SERVICE-CLIENT"
    - "CMP-SCHEDULER-WAVE-COORDINATOR"
    - "CMP-WORKFLOW-WAVE-MERGE"
    - "CMP-WORKFLOW-WORKER"
  contracts:
    - "CTR-FACTORY-INTAKE-API"
  invariants:
    - id: INV-INTAKE-AUTH-FAIL-CLOSED
      rule: "POST /v1/tickets and index-service query endpoints must reject missing/invalid Bearer tokens or unset token env vars with HTTP 401 using constant-time byte comparison."
      test_binding: "apps/intake/tests/test_intake.py::test_intake_bearer_auth_and_webhook_routing"
    - id: INV-INTAKE-WEBHOOK-BOUNDED
      rule: "GitHub and GitLab webhook endpoints must reject bodies exceeding max_webhook_bytes with HTTP 413 before parsing JSON or dispatching approval signals."
      test_binding: "apps/intake/tests/test_intake.py::test_intake_bearer_auth_and_webhook_routing"
    - id: INV-INTAKE-RETRIED-APPROVAL-PERSISTS
      rule: "Approval webhooks signaling retried workflows with -attempt-N workflow IDs must parse the ticket_id and persist record_ticket_approval and audit_events in PostgreSQL."
      test_binding: "apps/intake/tests/test_intake.py::test_intake_retried_ticket_approval_persists_db_and_audit"
    - id: INV-INDEX-NO-FLAG-OR-PATH-INJECTION
      rule: "ReadOnlyIndexService must reject leading-dash flags, NUL bytes, absolute paths, and '..' traversal before invoking eidos CLI with shell=False."
      test_binding: "apps/index-service/tests/test_index_service.py::test_index_service_blocks_injection_and_serves_queries"
    - id: INV-WAVE-BISECT-ISOLATES-CULPRITS
      rule: "WaveBisectCoordinator must merge every clean ticket in a disjoint wave and isolate only failing culprit ticket(s) via binary bisection without dropping healthy tickets."
      test_binding: "packages/factory-core/tests/test_wave_bisect.py::test_wave_bisect_merges_clean_and_isolates_culprits"
    - id: INV-WAVE-WORKFLOW-END-TO-END
      rule: "WaveMergeWorkflow must remain Temporal SandboxedWorkflowRunner-safe, select mutually disjoint ready tickets via LockManager.select_ready_wave, run GitWaveMergeDriver + WaveBisectCoordinator bisection, transition merged/culprit tickets and release locks, and persist circuit-breaker trips."
      test_binding: "apps/worker/tests/test_wave_merge_workflow.py::test_wave_merge_workflow_selects_bisects_and_updates_state"
    - id: INV-WORKER-PROVIDER-SEMAPHORE
      rule: "build_workers must create one control-plane worker on base_queue plus one worker per configured provider capped by max_concurrent_runs."
      test_binding: "apps/worker/tests/test_worker.py::test_factory_activities_and_provider_worker_queues"
    - id: INV-DEPLOY-ISOLATION
      rule: "Dockerfiles, Docker Compose, Kubernetes manifests/RBAC/NetworkPolicies, and .agents/environment.json must enforce non-root UIDs, pinned SHA-256 verified tool installs (Goose v1.64.0, OpenCode v2.6.7, orjson 3.13.0), zero secrets RBAC on the worker launcher, declared provider and MCP secretKeyRef mounts without envFrom on sandboxes, CoreDNS 53/5353 egress isolation, and POSIX-safe setup."
      test_binding: "tests/test_deploy_manifests.py::test_compose_and_kustomize_manifests_valid_and_isolated"
    - id: INV-ARCH-NO-CROSS-SERVICE-IMPORTS
      rule: "Python services under apps/{intake,index-service,console-api,worker}/ must never import sibling app packages or declare peer-service pyproject.toml dependencies; factory_core non-CLI subpackages must never import apps/* packages, and factory_core.contracts must contain zero temporalio imports."
      test_binding: "tests/test_no_cross_service_imports.py::test_no_cross_service_imports_or_peer_dependencies"
    - id: INV-ACP-PERMISSION-DENY-DEFAULT
      rule: "ACP request_permission must deny by default across built-in and HTTP MCP tools, rejecting unapproved kinds, read-only mutations, unknown servers, and non-allowlisted MCP tool names."
      test_binding: "packages/factory-core/tests/test_acp_dual_harness.py::test_acp_permission_enforcement_and_mcp_injection"
    - id: INV-RUNTIME-LEASE-CAPS
      rule: "acquire_runtime_lease must atomically enforce provider, agent, and ceiling caps with sorted advisory locks, reclaim expired leases, and require worker_id ownership on heartbeat and release."
      test_binding: "packages/factory-core/tests/test_runtime_leases.py::test_runtime_leases_enforce_provider_agent_and_ceiling_caps"
    - id: INV-RESOLVE-STAGE-AGENT-SNAPSHOT
      rule: "resolve_stage_agent must snapshot versioned agent profiles per stage (supporting optional triage skips, wrong-role rejection, and independent reviewer routing without provider shadowing) and abort running stages on lease loss."
      test_binding: "apps/worker/tests/test_agent_allocation_runtime.py::test_resolve_stage_agent_triage_and_reviewer_routing"
---
# Capability: Hosted Factory Runtime, Intake & Wave Merging

## Job To Be Done (JTBD)
Run `eidos-factory` as a self-hosted control plane (Docker Compose for local/single-VPS or cloud-agnostic Kustomize + gVisor on Kubernetes with dedicated migration Job and dynamic multi-repo `serve-worker --runner k8s` Deployment) with Bearer-authenticated ticket intake, GitHub/GitLab webhook dispatch, read-only Eidos context/blast-radius serving, per-provider Temporal workers, atomic PostgreSQL `runtime_leases` (`INV-RUNTIME-LEASE-CAPS`), deny-by-default ACP permissions (`INV-ACP-PERMISSION-DENY-DEFAULT`), versioned per-stage agent snapshots (`INV-RESOLVE-STAGE-AGENT-SNAPSHOT`), and wave-bisect merging.
