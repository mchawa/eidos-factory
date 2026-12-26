---
type: product/capability
id: CAP-HOSTED-FACTORY-RUNTIME
title: "Hosted Factory Runtime, Intake & Wave Merging"
domain: DOM-ORCHESTRATION
status: active
version: "0.5.0"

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
    - "CMP-INDEX-SNAPSHOT-BUILDER"
    - "CMP-INDEX-EMBEDDING-SERVER"
    - "CMP-SCHEDULER-WAVE-COORDINATOR"
    - "CMP-WORKFLOW-WAVE-MERGE"
    - "CMP-WORKFLOW-WORKER"
  contracts:
    - "CTR-FACTORY-INTAKE-API"
    - "CTR-FACTORY-INDEX-API"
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
    - id: INV-INDEX-SNAPSHOT-IMMUTABLE-AND-VERIFIED
      rule: "IndexSnapshotBuilder must export immutable SQLite index.db snapshots via online backup keyed by (repo_id, commit_sha, schema_version, embedding_schema_version), verify uncompressed and wire SHA-256 digests, enforce per-repo retention eviction, support direct GitHub/GitLab push webhook triggers, and persist admin_config.json atomically across restarts."
      test_binding: "apps/index-service/tests/test_index_snapshots.py::test_snapshot_backup_digest_keying_and_retention"
    - id: INV-INDEX-SNAPSHOT-NO-WORKER-WRITEBACK
      rule: "Snapshot endpoints on CNT-FACTORY-INDEX-SERVICE must remain strictly read-only (rejecting upload/PUT/PATCH/DELETE snapshot mutations and unsafe repo_id/sha traversal), reject unauthenticated requests with 401, and reject read-only INDEX_READ_TOKEN with HTTP 403 on /rebuild and /v1/admin/config."
      test_binding: "apps/index-service/tests/test_index_snapshots.py::test_snapshot_endpoints_reject_uploads_traversal_and_read_token_rebuild"
    - id: INV-INDEX-EMBED-BOUNDED-AND-AUTH
      rule: "POST /v1/embed must enforce Bearer auth (INDEX_READ_TOKEN or FACTORY_API_TOKEN), reject oversized batches, text lengths, or request bodies, honor is_query formatting returning base64 little-endian float32 vectors, and degrade gracefully with HTTP 503 when disabled or Harrier ONNX weights are unavailable."
      test_binding: "apps/index-service/tests/test_index_embeddings.py::test_embed_endpoint_auth_batch_limits_and_fallback"
    - id: INV-INDEX-SANDBOX-EGRESS-SCOPED
      rule: "Kubernetes NetworkPolicies and manifests must scope worker-sandbox egress to index-service TCP 8081 only (blocking 5432/7233/8080/8082), isolate INDEX_READ_TOKEN in a dedicated non-control index_read_secret_name Secret, configure single-replica RWO PVC index-service-data (snapshots + models, limits.memory=2Gi) and standalone index-only overlays without Temporal/worker/intake, and exclude eidos/.cache from both LocalDockerRunner and KubernetesSandboxRunner patch extraction."
      test_binding: "tests/test_deploy_manifests.py::test_index_service_and_sandbox_snapshot_isolation"
    - id: INV-INTAKE-PUSH-REBUILD-TRIGGER
      rule: "Intake GitHub push and GitLab Push Hook webhooks verified via ForgeBroker.verify_and_parse_push must dispatch idempotent POST /v1/repos/{repo_id}/index-snapshot/rebuild requests only for default-branch pushes on index-enabled repos and fail open when index-service is unreachable."
      test_binding: "apps/intake/tests/test_intake.py::test_intake_push_webhook_triggers_idempotent_rebuild"
---
# Capability: Hosted Factory Runtime, Intake & Wave Merging

## Job To Be Done (JTBD)
Run `eidos-factory` as a self-hosted control plane (Docker Compose for local/single-VPS, standalone Remote Index Only Compose/Kustomize overlays without Temporal or LLM keys, or full cloud-agnostic Kustomize + gVisor on Kubernetes with dedicated migration Job and dynamic multi-repo `serve-worker --runner k8s` Deployment) with Bearer-authenticated ticket intake, GitHub/GitLab webhook dispatch (including default-branch push index-snapshot rebuilds via `INV-INTAKE-PUSH-REBUILD-TRIGGER`), DB-free multi-repo immutable index snapshot serving and warm Harrier ONNX embeddings (`CTR-FACTORY-INDEX-API`, `INV-INDEX-SNAPSHOT-IMMUTABLE-AND-VERIFIED`, `INV-INDEX-SNAPSHOT-NO-WORKER-WRITEBACK`, `INV-INDEX-EMBED-BOUNDED-AND-AUTH`, `INV-INDEX-SANDBOX-EGRESS-SCOPED`), per-provider Temporal workers, atomic PostgreSQL `runtime_leases` (`INV-RUNTIME-LEASE-CAPS`), deny-by-default ACP permissions (`INV-ACP-PERMISSION-DENY-DEFAULT`), versioned per-stage agent snapshots (`INV-RESOLVE-STAGE-AGENT-SNAPSHOT`), and wave-bisect merging.
