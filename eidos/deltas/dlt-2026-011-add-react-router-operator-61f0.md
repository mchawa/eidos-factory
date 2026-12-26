---
type: delta/mutation
id: DLT-2026-011-ADD-REACT-ROUTER-OPERATOR-61F0
title: "Add React Router Operator Console and Console Ops API"
status: applied
vcs:
  branch: feat/operator-console
  base_commit: "81cfe88cf8ca097184821955538a299c5623b6b7"
intent:
  kind: feature
  motivation: "Deliver a separate full-stack React Router v8 Operator Console and dedicated Python Console Ops API with real-time SSE, contention/wave visualizations, readiness ramp tracking, and audited mutating lifecycle controls."
mutations:
  - operation: add
    target: CNT-FACTORY-CONSOLE-API
    details: "Introduce dedicated presentation-tier Console Ops API container in src/eidos_factory/console_api."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/console_api"
        decisions.id:
          - "DEC-CONSOLE-SEPARATE-OPS-API"
      body:
        contains:
          - "create_console_api_app"
          - "build_lock_contention_graph"
  - operation: add
    target: CMP-CONSOLE-API-APP
    details: "Add Starlette HTTP + SSE console ops application in src/eidos_factory/console_api/app.py."
    expect:
      frontmatter:
        container: "CNT-FACTORY-CONSOLE-API"
        source_path: "src/eidos_factory/console_api/app.py"
      body:
        contains:
          - "TemporalConsoleController"
          - "create_console_api_app"
  - operation: add
    target: CTR-FACTORY-CONSOLE-API
    details: "Define OpenAPI 3.1 contract in src/eidos_factory/console_api/openapi.yaml covering read aggregations, SSE, and mutating controls."
    expect:
      frontmatter:
        version: "0.1.0"
        specification_file: "src/eidos_factory/console_api/openapi.yaml"
      body:
        contains:
          - "/v1/overview"
          - "/v1/tickets/{ticket_id}/approve-spec"
          - "/v1/events/stream"
  - operation: add
    target: CNT-FACTORY-CONSOLE-WEB
    details: "Introduce standalone full-stack React Router v8 SSR Operator Console container in web/app."
    expect:
      frontmatter:
        source_path: "web/app"
        contracts.consumes:
          - "CTR-FACTORY-CONSOLE-API"
      body:
        contains:
          - "requireOperatorSession"
          - "createConsoleApiClient"
  - operation: add
    target: DS-FACTORY-CONSOLE
    details: "Establish W3C Design Tokens design system (tokens.json + system.md) for light and dark operator console themes."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-DS-VANILLA-CSS-TOKENS"
      body:
        contains:
          - "IBM Plex Sans"
  - operation: add
    target: CLT-FACTORY-CONSOLE
    details: "Define React Router v8 web client specification linking all 7 console screens and 2 operator flows."
    expect:
      frontmatter:
        container: "CNT-FACTORY-CONSOLE-WEB"
        design_system: "DS-FACTORY-CONSOLE"
        decisions.id:
          - "DEC-CLT-REACT-ROUTER-SSR-BFF"
      body:
        contains:
          - "INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE"
  - operation: add
    target: SCR-MISSION-CONTROL
    details: "Add Mission Control & Concurrency Ramp screen spec."
    expect:
      frontmatter:
        route: "/"
  - operation: add
    target: SCR-APPROVAL-INBOX
    details: "Add Spec Approval Inbox screen spec."
    expect:
      frontmatter:
        route: "/approvals"
  - operation: add
    target: SCR-TICKETS-QUEUE
    details: "Add Tickets Queue & Submission screen spec."
    expect:
      frontmatter:
        route: "/tickets"
  - operation: add
    target: SCR-TICKET-DETAIL
    details: "Add Ticket Execution Inspector screen spec."
    expect:
      frontmatter:
        route: "/tickets/:ticketId"
  - operation: add
    target: SCR-CONFLICT-GRAPH
    details: "Add Conflict & Lock Dependency Graph screen spec."
    expect:
      frontmatter:
        route: "/locks"
  - operation: add
    target: SCR-WAVE-QUEUE
    details: "Add Wave Merge Queue & Bisection screen spec."
    expect:
      frontmatter:
        route: "/waves"
  - operation: add
    target: SCR-AUDIT-CONFIG
    details: "Add Audit Stream & Factory Config screen spec."
    expect:
      frontmatter:
        route: "/audit"
  - operation: add
    target: FLOW-SPEC-APPROVAL
    details: "Add Option 1 operator spec approval flow."
    expect:
      frontmatter:
        flow_type: "client_internal"
  - operation: add
    target: FLOW-TICKET-LIFECYCLE-OPS
    details: "Add operator ticket submission, contention diagnosis, and recovery control flow."
    expect:
      frontmatter:
        flow_type: "client_internal"
  - operation: add
    target: CAP-OPERATOR-CONSOLE
    details: "Add Operator Console & Control-Plane Ops capability binding design specs, containers, contracts, and 5 invariants."
    expect:
      frontmatter:
        domain: "DOM-ORCHESTRATION"
        technical.invariants.id:
          - "INV-CONSOLE-API-AUTH-FAIL-CLOSED"
          - "INV-CONSOLE-NO-SECRET-LEAKAGE"
          - "INV-CONSOLE-MUTATION-AUDIT-LOG"
          - "INV-CONSOLE-APPROVAL-HASH-GUARD"
          - "INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE"
      body:
        contains:
          - "PER-FACTORY-OPERATOR"
  - operation: add
    target: INV-CONSOLE-API-AUTH-FAIL-CLOSED
    details: "Enforce fail-closed constant-time Bearer auth on all Console API /v1/* endpoints."
    expect:
      frontmatter:
        rule: "HTTP 401"
        test_binding: "tests/test_console_api.py::test_console_api_auth_fail_closed"
  - operation: add
    target: INV-CONSOLE-NO-SECRET-LEAKAGE
    details: "Enforce zero secret value leakage in GET /v1/config and /v1/overview."
    expect:
      frontmatter:
        rule: "api_key_env"
        test_binding: "tests/test_console_api.py::test_console_config_never_leaks_secret_values"
  - operation: add
    target: INV-CONSOLE-MUTATION-AUDIT-LOG
    details: "Enforce audit_events logging for every mutating Console API operation."
    expect:
      frontmatter:
        rule: "audit_events"
        test_binding: "tests/test_console_api.py::test_console_mutations_record_audit_events_and_enforce_guards"
  - operation: add
    target: INV-CONSOLE-APPROVAL-HASH-GUARD
    details: "Enforce exact 64-hex contract hash and awaiting_spec_approval state guard before signaling Temporal."
    expect:
      frontmatter:
        rule: "approved_contract_hash"
        test_binding: "tests/test_console_api.py::test_console_approve_spec_enforces_contract_hash_and_state"
  - operation: add
    target: INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE
    details: "Enforce HttpOnly SameSite=Strict server-side session cookies without leaking FACTORY_API_TOKEN to client code."
    expect:
      frontmatter:
        rule: "HttpOnly"
        test_binding: "web/tests/session.server.test.ts::test_session_cookie_security_and_no_token_exposure"
  - operation: modify
    target: CMP-DB-REPOSITORY
    details: "Extend FactoryStateStore, InMemoryFactoryStateStore, and PostgresFactoryStateStore with console query, metric cohort, ticket creation/retry/flag, worker_runs, wave_batches, and audit_events listing methods."
    expect:
      body:
        contains:
          - "RepoRecord"
          - "WorkerRunRecord"
          - "WaveBatchRecord"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Expose serve_console_api command in CNT-FACTORY-CLI public surface."
    expect:
      body:
        contains:
          - "serve_console_api"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Expose serve_console_api command in CMP-FACTORY-CLI-APP public surface."
    expect:
      body:
        contains:
          - "serve_console_api"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.9.0 and document eidos-factory serve-console-api."
    expect:
      frontmatter:
        version: "0.9.0"
      body:
        contains:
          - "serve-console-api"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Register CNT-FACTORY-CONSOLE-API and CNT-FACTORY-CONSOLE-WEB in the C4 Level 2 Container Overview."
    expect:
      body:
        contains:
          - "CNT-FACTORY-CONSOLE-API"
          - "CNT-FACTORY-CONSOLE-WEB"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Add web_app archetype, DEC-SYS-CONSOLE-REACT-ROUTER-BFF decision, and React Router v8 profile."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-CONSOLE-REACT-ROUTER-BFF"
      body:
        contains:
          - "React Router"
---
# SpecDelta: Add React Router Operator Console and Console Ops API

## Problem Statement
`eidos-factory` currently exposes only write-oriented ticket/webhook ingestion (`CNT-FACTORY-INTAKE`) and CLI tools. Operators ramping from 5 to 1,000 parallel issues have no dedicated control-plane console to monitor pipeline flow, triage Option 1 `awaiting_spec_approval` PRs, diagnose `delta_locks` contention, inspect `wave_batches` bisection, evaluate Phase 4 readiness metrics, or invoke audited mutating lifecycle controls.

## Proposed Specification Changes
- Introduce a separate Python Console Ops API (`CNT-FACTORY-CONSOLE-API`, `CMP-CONSOLE-API-APP`, `CTR-FACTORY-CONSOLE-API`) served via `eidos-factory serve-console-api` on port `8082`.
- Introduce a standalone full-stack React Router v8 SSR Operator Console (`CNT-FACTORY-CONSOLE-WEB`, `CLT-FACTORY-CONSOLE`, `DS-FACTORY-CONSOLE`, 7 `SCR-*` screens, 2 `FLOW-*` flows) in `web/` on port `3000`, using signed `HttpOnly` cookie sessions so `FACTORY_API_TOKEN` stays strictly server-side.
- Extend `CMP-DB-REPOSITORY` (`CNT-FACTORY-DB` covered via `CMP-DB-REPOSITORY`) with typed read/query/mutation methods for repos, tickets, worker runs, wave batches, audit events, and readiness metric cohorts.
- Bind `CAP-OPERATOR-CONSOLE` with 5 security and audit invariants (`INV-CONSOLE-API-AUTH-FAIL-CLOSED`, `INV-CONSOLE-NO-SECRET-LEAKAGE`, `INV-CONSOLE-MUTATION-AUDIT-LOG`, `INV-CONSOLE-APPROVAL-HASH-GUARD`, `INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE`).
- Package both new services in `docker/Dockerfile.console`, `deploy/compose/docker-compose.yml`, and `deploy/k8s/base/` with least-privilege secrets and strict NetworkPolicies.

## Implementation Plan
1. **Persistence & Read/Mutation Store (`CMP-DB-REPOSITORY`)**: Add `RepoRecord`, `WorkerRunRecord`, `WaveBatchRecord`, and full query/create/retry/flag/metric methods to `src/eidos_factory/db/repository.py` and `src/eidos_factory/db/__init__.py` (`covered via CMP-DB-REPOSITORY`), with unit tests in `tests/test_db_repository.py`.
2. **Console Ops API & CLI (`CNT-FACTORY-CONSOLE-API`, `CMP-CONSOLE-API-APP`, `CTR-FACTORY-CONSOLE-API`, `CTR-FACTORY-CLI`)**: Implement `src/eidos_factory/console_api/app.py`, `src/eidos_factory/console_api/__init__.py`, `src/eidos_factory/console_api/openapi.yaml`, and `serve-console-api` in `src/eidos_factory/cli.py` (plus `CONSOLE_SESSION_SECRET` sandbox scrubbing in `serve-worker`), and align retried workflow ID resolution in `src/eidos_factory/intake/app.py` (body-only; no spec mutation), keeping zero stdlib `json`/`yaml` imports (`INV-DB-ALEMBIC-MIGRATIONS`) and zero LLM SDKs (`POL-ZERO-LLM-SDKS`), tested in `tests/test_console_api.py`, `tests/test_intake.py`, and `tests/test_cli.py`.
3. **Full-Stack React Router v8 Console (`CNT-FACTORY-CONSOLE-WEB`, `CLT-FACTORY-CONSOLE`, `DS-FACTORY-CONSOLE`)**: Build `web/` in React Router v8 SSR framework mode with W3C token-aligned Vanilla CSS (light + dark themes), `HttpOnly` session cookies (`web/app/lib/session.server.ts`), typed BFF API client (`web/app/lib/api.server.ts`), SSE proxy (`/api/events`), blast-radius preview proxy (`/api/blast-radius`), all 7 screens, virtualized 1,000-row ticket queue, interactive SVG `delta_locks` contention graph, `wave_batches` binary-bisection tree visualizer, and full mutating controls, tested with Vitest (`web/tests/`).
4. **Containers, Manifests & Documentation**: Add `docker/Dockerfile.console`, update `deploy/compose/docker-compose.yml`, `deploy/compose/.env.example`, `deploy/k8s/base/{console-api.yaml,console.yaml,kustomization.yaml,networkpolicy.yaml,secret.example.yaml}` (`tests/test_deploy_manifests.py`), update `docs/src/` + `docs/zensical.toml` + `README.md`, verify `zensical build --strict`, run full Python & TypeScript test suites, verify in a live browser, run `eidos delta verify`, adversarial diff review, `eidos delta apply`, and final `eidos drift`.

## Non-Goals
- No modifications to `mchawa/eidos` core (`DEC-SYS-SEPARATE-EXECUTION-PLANE`).
- No LLM SDK dependencies in `pyproject.toml` or `web/package.json` (`POL-ZERO-LLM-SDKS`).
- No replacement of GitHub/GitLab PR diff review UI or Temporal's low-level workflow history debugger.
