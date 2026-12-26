---
type: design/flow
id: FLOW-SPEC-APPROVAL
title: "Operator Spec Approval Flow"
status: active
version: "0.1.0"
flow_type: client_internal
steps:
  - step: 1
    title: "Triage Pending Spec Approvals"
    screen: SCR-APPROVAL-INBOX
    client: CLT-FACTORY-CONSOLE
    action: "Review tickets in awaiting_spec_approval ordered by wait age, inspecting DLT-* ID, canonical SHA-256 contract hash, declared lock scopes, and active lock conflicts."
    outcome: "Operator identifies a Draft PR SpecDelta ready for approval."
  - step: 2
    title: "Inspect Draft PR or Ticket Context"
    screen: SCR-TICKET-DETAIL
    client: CLT-FACTORY-CONSOLE
    action: "Open deep-linked GitHub/GitLab Draft PR or inspect ticket runs, contract hash, and blast-radius locks."
    outcome: "Operator confirms the contract hash matches the reviewed mutations and expect clauses."
  - step: 3
    title: "Approve Spec via Console Action"
    screen: SCR-APPROVAL-INBOX
    client: CLT-FACTORY-CONSOLE
    action: "Confirm contract hash and submit the Approve Spec action (POST /v1/tickets/{id}/approve-spec)."
    outcome: "Console API verifies contract hash and state, signals Temporal SinglePRTicketWorkflow.approve_spec, records approval metadata, and appends an immutable audit event."
---
# Flow: Operator Spec Approval Flow

Governs human-in-the-loop Option 1 SpecDelta approval from the Operator Console while keeping canonical SHA-256 contract-hash verification (`INV-CONSOLE-APPROVAL-HASH-GUARD`) and Forge PR traceability intact.
