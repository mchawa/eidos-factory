---
type: delta/mutation
id: DLT-2026-022-OPERATOR-CONSOLE-E13E
title: "Operator Console Setup Wizard, Agents Hub, Revisions Rollback, and Auto Ticket Dispatch"
status: applied
intent:
  kind: feature
  motivation: "Deliver the Operator Console UI (apps/console/) over Delta 1's PostgreSQL 18 config API and Delta 2's ACP dual-harness runtime: auto-redirect first-boot /setup wizard, /agents management hub (Agents, Tools & MCPs, Providers & Concurrency, Harnesses, Allocation Rules + simulator, Settings & Repos), revision history with diff preview and one-click rollback, live SSE utilization updates, Auto ticket dispatch with domain_tag/labels/per-stage overrides, and removal of stale factory.yaml UI copy."
vcs:
  branch: main
  base_commit: 7316df78c603e61a754882df4db0fbf50c28d002
mutations:
  - operation: add
    target: SCR-SETUP-WIZARD
    details: "Add /setup first-boot wizard screen collecting repository, provider env var reference, and default model without storing raw secrets."
    expect:
      frontmatter:
        route: "/setup"
      body:
        contains:
          - "setup_completed"
  - operation: add
    target: SCR-AGENTS-HUB
    details: "Add /agents hub screen managing Agents, Tools & MCPs, Providers & Concurrency, Harnesses, Allocation Rules with preview simulator, Settings & Repos, live utilization bars, and revision diff/rollback."
    expect:
      frontmatter:
        route: "/agents"
      body:
        contains:
          - "Allocation"
          - "MCP"
          - "rollback"
  - operation: modify
    target: CLT-FACTORY-CONSOLE
    details: "Register SCR-SETUP-WIZARD and SCR-AGENTS-HUB in CLT-FACTORY-CONSOLE (0.2.0)."
    expect:
      frontmatter:
        version: "0.2.0"
        screens:
          - "SCR-SETUP-WIZARD"
          - "SCR-AGENTS-HUB"
  - operation: modify
    target: SCR-AUDIT-CONFIG
    details: "Replace stale factory.yaml UI wording with PostgreSQL 18 settings inspector and link to /agents?tab=settings."
    expect:
      body:
        contains:
          - "PostgreSQL 18"
        not_contains:
          - "factory.yaml"
  - operation: modify
    target: FLOW-TICKET-LIFECYCLE-OPS
    details: "Update Step 1 to default ticket dispatch to Auto allocation with optional domain_tag, labels, and per-stage agent overrides."
    expect:
      body:
        contains:
          - "Auto"
          - "domain_tag"
  - operation: modify
    target: CNT-FACTORY-CONSOLE-WEB
    details: "Include /setup, /agents, /api/allocations/preview, /api/revisions, extended SSE_MUTATION_EVENTS, and Auto ticket dispatch in Console Web container boundary."
    expect:
      body:
        contains:
          - "SCR-SETUP-WIZARD"
          - "SCR-AGENTS-HUB"
          - "lease_changed"
  - operation: modify
    target: CAP-OPERATOR-CONSOLE
    details: "Extend CAP-OPERATOR-CONSOLE (0.3.0) with SCR-SETUP-WIZARD, SCR-AGENTS-HUB, INV-CONSOLE-WEB-SETUP-REDIRECT, and INV-CONSOLE-WEB-AUTO-DISPATCH."
    expect:
      frontmatter:
        version: "0.3.0"
        experience.screens:
          - "SCR-SETUP-WIZARD"
          - "SCR-AGENTS-HUB"
        technical.invariants.id:
          - "INV-CONSOLE-WEB-SETUP-REDIRECT"
          - "INV-CONSOLE-WEB-AUTO-DISPATCH"
      body:
        contains:
          - "INV-CONSOLE-WEB-SETUP-REDIRECT"
          - "INV-CONSOLE-WEB-AUTO-DISPATCH"
  - operation: add
    target: INV-CONSOLE-WEB-SETUP-REDIRECT
    details: "Bind first-boot /setup redirect invariant to Vitest route test."
    expect:
      frontmatter:
        rule: "setup_completed is false"
        test_binding: "apps/console/tests/agents-hub.test.tsx::test_setup_wizard_redirect_and_completion"
  - operation: add
    target: INV-CONSOLE-WEB-AUTO-DISPATCH
    details: "Bind Auto-default ticket dispatch with domain_tag, labels, and per-stage agent overrides invariant to Vitest component/route test."
    expect:
      frontmatter:
        rule: "SubmitTicketDrawer must default to Auto"
        test_binding: "apps/console/tests/agents-hub.test.tsx::test_submit_drawer_auto_dispatch_and_overrides"
---
# SpecDelta: Operator Console Setup Wizard, Agents Hub, Revisions Rollback, and Auto Ticket Dispatch

## Problem Statement
Deltas 1 and 2 delivered PostgreSQL 18 configuration APIs, revision history/rollback, priority allocation rules, HTTP-only MCP servers, dual ACP harnesses, and live `runtime_leases` utilization — but the React Router v8 Operator Console (`apps/console/`) still lacks `/setup`, `/agents`, revision diff/rollback drawers, live utilization bars, Auto ticket dispatch with overrides, and still shows stale `factory.yaml` copy in `/audit`.

## Proposed Specification Changes
- Add `SCR-SETUP-WIZARD` (`/setup`) and `SCR-AGENTS-HUB` (`/agents`) under `CLT-FACTORY-CONSOLE` (`0.2.0`).
- Replace stale `factory.yaml` UI text on `SCR-AUDIT-CONFIG` with PostgreSQL 18 settings wording.
- Update `FLOW-TICKET-LIFECYCLE-OPS` for Auto-default ticket dispatch with `domain_tag`, `labels`, and per-stage overrides.
- Update `CNT-FACTORY-CONSOLE-WEB` for `/setup`, `/agents`, BFF proxy routes (`/api/allocations/preview`, `/api/revisions`), and the 8 new SSE mutation events (`settings_updated`, `repo_updated`, `provider_updated`, `harness_updated`, `mcp_updated`, `agent_updated`, `allocation_updated`, `lease_changed`).
- Extend `CAP-OPERATOR-CONSOLE` (`0.3.0`) with `INV-CONSOLE-WEB-SETUP-REDIRECT` and `INV-CONSOLE-WEB-AUTO-DISPATCH`.

## Implementation Plan
1. **Types & Server API Client**: Extend `apps/console/app/lib/types.ts` and `apps/console/app/lib/api.server.ts` with Setup, Settings, Repos, Providers, Harnesses, MCPs, Agents, Revisions, Rollback, Utilization, Allocations, and Auto ticket dispatch payloads.
2. **Routes & BFF Proxies**: Register `/setup`, `/agents`, `/api/allocations/preview`, and `/api/revisions` in `apps/console/app/routes.ts`; wire auto-redirect when `setup_completed === false` and 8 new SSE events in `apps/console/app/routes/console-layout.tsx`.
3. **Interactive UI Components**: Build `apps/console/app/routes/setup.tsx`, `apps/console/app/routes/agents.tsx`, `apps/console/app/components/RevisionHistorySheet.tsx`, and `apps/console/app/components/AllocationSimulator.tsx`; upgrade `apps/console/app/components/SubmitTicketDrawer.tsx`, `apps/console/app/routes/tickets.tsx`, and `apps/console/app/routes/audit.tsx`.
4. **Tests, Specs & Verification**: Add `apps/console/tests/agents-hub.test.tsx`, update `apps/console/tests/api.server.test.ts`, co-evolve specs & docs, run `pnpm run typecheck && pnpm run test && pnpm run build`, full Python suite (`>= 90%` coverage), strict Zensical build, `eidos delta verify/audit`, fresh adversarial diff review + blocker re-review, and `eidos delta apply`.

## Non-Goals
- Storing or rendering raw secret values in browser JavaScript or React Router loader data (`INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE`).
- Changes to Python backends (Deltas 1 and 2 are already applied).
- `stdio` MCP server forms.
