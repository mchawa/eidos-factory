---
type: design/flow
id: FLOW-TICKET-LIFECYCLE-OPS
title: "Operator Ticket Lifecycle Control Flow"
status: active
version: "0.1.0"
flow_type: client_internal
steps:
  - step: 1
    title: "Preview Blast Radius and Submit Ticket"
    screen: SCR-TICKETS-QUEUE
    client: CLT-FACTORY-CONSOLE
    action: "Enter ticket title, mode, optional domain_tag, labels, Auto routing (or manual provider/model override), per-stage agent overrides, and optional file_paths; invoke Blast-Radius Preview before submitting."
    outcome: "Ticket is persisted in PostgreSQL, SinglePRTicketWorkflow starts in Temporal, and an audit event is recorded."
  - step: 2
    title: "Diagnose Contention or Failure"
    screen: SCR-CONFLICT-GRAPH
    client: CLT-FACTORY-CONSOLE
    action: "Inspect active delta_locks blocking chains or inspect worker_runs and audit_events on SCR-TICKET-DETAIL."
    outcome: "Operator identifies blocking tickets, stale locks, or failing culprit PRs."
  - step: 3
    title: "Execute Mutating Recovery Control"
    screen: SCR-TICKET-DETAIL
    client: CLT-FACTORY-CONSOLE
    action: "Invoke Cancel, Retry, Force Release Locks, Update Outcome Flags, or Trip/Reset Wave Circuit Breaker."
    outcome: "Control-plane state updates durably, locks clean up safely, and every mutation is logged in audit_events (INV-CONSOLE-MUTATION-AUDIT-LOG)."
---
# Flow: Operator Ticket Lifecycle Control Flow

Covers end-to-end operator submission (defaulting to Auto allocation with optional `domain_tag`, labels, and per-stage overrides), contention diagnosis, failure recovery, and ramp governance controls across the Operator Console.
