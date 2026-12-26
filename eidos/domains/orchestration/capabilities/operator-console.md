---
type: product/capability
id: CAP-OPERATOR-CONSOLE
title: "Operator Console & Control-Plane Ops"
domain: DOM-ORCHESTRATION
status: active
version: "0.2.1"

business:
  personas:
    - eidos/personas/factory-operator.md
  policies:
    - eidos/policies/zero-llm-sdks.md

experience:
  clients:
    - CLT-FACTORY-CONSOLE
  design_systems:
    - DS-FACTORY-CONSOLE
  screens:
    - SCR-MISSION-CONTROL
    - SCR-APPROVAL-INBOX
    - SCR-TICKETS-QUEUE
    - SCR-TICKET-DETAIL
    - SCR-CONFLICT-GRAPH
    - SCR-WAVE-QUEUE
    - SCR-AUDIT-CONFIG
  flows:
    - FLOW-SPEC-APPROVAL
    - FLOW-TICKET-LIFECYCLE-OPS

technical:
  containers:
    - "CNT-FACTORY-CONSOLE-API"
    - "CNT-FACTORY-CONSOLE-WEB"
    - "CNT-FACTORY-DB"
    - "CNT-FACTORY-CLI"
  components:
    - "CMP-CONSOLE-API-APP"
    - "CMP-DB-REPOSITORY"
    - "CMP-FACTORY-CLI-APP"
  contracts:
    - "CTR-FACTORY-CONSOLE-API"
    - "CTR-FACTORY-CLI"
  invariants:
    - id: INV-CONSOLE-API-AUTH-FAIL-CLOSED
      rule: "All /v1/* endpoints on CNT-FACTORY-CONSOLE-API (including /v1/events/stream and all mutating actions) must reject missing/invalid Bearer tokens or unset FACTORY_API_TOKEN with HTTP 401 using constant-time byte comparison."
      test_binding: "apps/console-api/tests/test_console_api.py::test_console_api_auth_fail_closed"
    - id: INV-CONSOLE-NO-SECRET-LEAKAGE
      rule: "GET /v1/config and /v1/overview must expose only environment variable names (e.g. api_key_env) and never leak secret values such as FACTORY_API_TOKEN, DATABASE_URL, GITHUB_TOKEN, or provider API keys."
      test_binding: "apps/console-api/tests/test_console_api.py::test_console_config_never_leaks_secret_values"
    - id: INV-CONSOLE-MUTATION-AUDIT-LOG
      rule: "Every successful mutating Console API operation (submit, approve-spec, cancel, retry, release-locks, flags, waves/run, circuit-breaker trip/reset, maintenance archive) must record an append-only audit_events row attributed to the operator actor."
      test_binding: "apps/console-api/tests/test_console_api.py::test_console_mutations_record_audit_events_and_enforce_guards"
    - id: INV-CONSOLE-APPROVAL-HASH-GUARD
      rule: "POST /v1/tickets/{ticket_id}/approve-spec must fail closed (HTTP 409/400) unless the ticket is in awaiting_spec_approval with a valid 64-hex approved_contract_hash matching the operator-confirmed hash before signaling Temporal."
      test_binding: "apps/console-api/tests/test_console_api.py::test_console_approve_spec_enforces_contract_hash_and_state"
    - id: INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE
      rule: "Circuit-breaker trips and resets must persist in PostgreSQL circuit_breaker_state and enforce dispatch gating consistently across console-api replicas, intake POST /v1/tickets, and WaveMergeWorkflow."
      test_binding: "tests/test_cross_service_breaker.py::test_circuit_breaker_persisted_and_enforced_across_services"
    - id: INV-CONSOLE-SSE-PG-NOTIFY
      rule: "Console API /v1/events/stream SSE subscribers must receive operational updates broadcast from other processes or replicas over PostgreSQL LISTEN/NOTIFY (eidos_factory_events)."
      test_binding: "apps/console-api/tests/test_console_api.py::test_console_sse_receives_cross_process_store_events"
    - id: INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE
      rule: "CNT-FACTORY-CONSOLE-WEB must verify operator tokens strictly server-side using constant-time comparison and issue HttpOnly SameSite=Strict session cookies without embedding FACTORY_API_TOKEN in serialized loader data or cookies."
      test_binding: "apps/console/tests/session.server.test.ts::test_session_cookie_security_and_no_token_exposure"
    - id: INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET
      rule: "When CONSOLE_TRUSTED_USER_HEADER and CONSOLE_TRUSTED_PROXY_SECRET are configured, CNT-FACTORY-CONSOLE-WEB must verify the proxy shared secret header in constant time and fail closed (ignoring the user header) when missing or mismatched."
      test_binding: "apps/console/tests/session.server.test.ts::test_trusted_proxy_secret_enforces_constant_time_fail_closed"
---
# Capability: Operator Console & Control-Plane Ops

## Job To Be Done (JTBD)
Give [`PER-FACTORY-OPERATOR`](../../../personas/factory-operator.md) a separate, full-stack React Router v8 operator control tower backed by a dedicated Python Console Ops API (`CNT-FACTORY-CONSOLE-API`) to monitor 5–1,000 concurrent tickets, triage Option 1 Draft PR approvals, diagnose `delta_locks` contention and `wave_batches` bisection, evaluate Phase 4 readiness ramp metrics, and execute audited mutating lifecycle controls without exposing secrets to the browser.
