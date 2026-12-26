---
type: design/client
id: CLT-FACTORY-CONSOLE
title: "Eidos Factory Operator Console Web Client"
status: active
version: "0.3.0"
platform: web
design_system: DS-FACTORY-CONSOLE
container: CNT-FACTORY-CONSOLE-WEB
screens:
  - SCR-MISSION-CONTROL
  - SCR-APPROVAL-INBOX
  - SCR-TICKETS-QUEUE
  - SCR-TICKET-DETAIL
  - SCR-CONFLICT-GRAPH
  - SCR-WAVE-QUEUE
  - SCR-AUDIT-CONFIG
  - SCR-SETUP-WIZARD
  - SCR-AGENTS-HUB
  - SCR-REMOTE-INDEX
flows:
  - FLOW-SPEC-APPROVAL
  - FLOW-TICKET-LIFECYCLE-OPS
decisions:
  - id: DEC-CLT-REACT-ROUTER-SSR-BFF
    title: "Build Operator Console as a Separate Full-Stack React Router v8 SSR Application"
    decision: "Implement the operator frontend in apps/console/ using React Router v8 framework mode (server loaders, server actions, HttpOnly signed cookie sessions, and SSE proxying) communicating strictly with CNT-FACTORY-CONSOLE-API over the internal network."
    rationale: "Keeps FACTORY_API_TOKEN strictly server-side, decouples operator UI deploys from webhook intake, and provides native full-stack form mutations with instant revalidation."
    rejected_alternatives:
      - option: "Embed a static SPA inside CNT-FACTORY-INTAKE"
        reason_rejected: "Couples operator UI lifecycle to external webhook ingestion and pushes Bearer token management into browser storage."
      - option: "Pure HTMX server-rendered templates inside Python"
        reason_rejected: "Insufficient interactivity for 1,000-row virtualized ticket filtering, interactive delta_locks contention graphs, and wave bisection visualizations."
---
# Client: Eidos Factory Operator Console Web Client

## Platform Scope
Full-stack React Router v8 SSR web application (`apps/console/`) serving [`PER-FACTORY-OPERATOR`](../../../personas/factory-operator.md). All authentication cookies are `HttpOnly; SameSite=Strict`; `FACTORY_API_TOKEN` never crosses to browser JavaScript (`INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE`).
