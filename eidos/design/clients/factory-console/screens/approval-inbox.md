---
type: design/screen
id: SCR-APPROVAL-INBOX
title: "Spec Approval Inbox"
status: active
version: "0.1.0"
route: "/approvals"
states:
  - name: empty
    description: "Zero tickets awaiting_spec_approval; displays link to active Tickets Queue."
  - name: active
    description: "Lists Draft SpecDelta PRs ordered by wait age with contract hash, declared lock scopes, conflict warnings, Forge deep links, and Approve Spec / Cancel actions."
---
# Screen: Spec Approval Inbox

Dedicated triage queue targeting the primary human bottleneck at 5–1,000 concurrency: Option 1 `awaiting_spec_approval` Draft PRs with canonical SHA-256 contract hash confirmation and direct Forge PR links.
