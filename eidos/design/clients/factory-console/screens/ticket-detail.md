---
type: design/screen
id: SCR-TICKET-DETAIL
title: "Ticket Execution Inspector"
status: active
version: "0.1.0"
route: "/tickets/:ticketId"
states:
  - name: active
    description: "Shows lifecycle stepper, DLT/EXP contract hash metadata, mutating controls (approve-spec, cancel, retry, force release locks, missed_conflict/reverted flags), worker_runs receipts, active locks, and audit events."
  - name: not_found
    description: "Clear 404 state with return navigation to /tickets."
---
# Screen: Ticket Execution Inspector

Deep diagnostic and operational control view for a single ticket, its sandboxed `worker_runs`, active `delta_locks`, parent/child exploration lineage, and immutable `audit_events`.
