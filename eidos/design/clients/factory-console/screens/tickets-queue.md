---
type: design/screen
id: SCR-TICKETS-QUEUE
title: "Tickets Queue & Submission"
status: active
version: "0.1.0"
route: "/tickets"
states:
  - name: empty
    description: "No tickets matching active filters with call-to-action to submit a ticket."
  - name: active
    description: "Virtualized high-density work queue supporting 1,000+ tickets, search, state/mode/repo filters, inline cancel/retry, and slide-over Submit Ticket drawer with Blast-Radius Preview."
---
# Screen: Tickets Queue & Submission

High-density virtualized ticket queue and ticket submission drawer integrating live `/v1/blast-radius` previews from `CNT-FACTORY-INDEX-SERVICE` before dispatching new workflows.
