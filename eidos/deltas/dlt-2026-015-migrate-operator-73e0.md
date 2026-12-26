---
type: delta/mutation
id: DLT-2026-015-MIGRATE-OPERATOR-73E0
title: Migrate Operator Console to Tailwind v4 and shadcn/ui with A11y and Perf Hardening
status: applied
intent:
  kind: enabler
  motivation: Migrate apps/console/ to Tailwind CSS v4 + Radix-backed shadcn/ui primitives mapped to W3C design tokens (tokens.json), fixing WCAG 2.2 AA contrast failures, keyboard/dialog accessibility gaps, SSE revalidation storms, inline useFetcher mutations, strict integer validation, and design-system drift.
mutations:
  - operation: modify
    target: DS-FACTORY-CONSOLE
    details: "Bump DS-FACTORY-CONSOLE to 0.2.0, replace DEC-DS-VANILLA-CSS-TOKENS with DEC-DS-TAILWIND-V4-SHADCN, sync tokens.json with full semantic/density/shadow tokens, and document WCAG 2.2 AA contrast and motion guarantees."
    expect:
      frontmatter:
        version: "0.2.0"
        decisions.id:
          - "DEC-DS-TAILWIND-V4-SHADCN"
      body:
        contains:
          - "WCAG 2.2 AA Contrast"
          - "data-density=\"compact\""
        not_contains:
          - "DEC-DS-VANILLA-CSS-TOKENS"
tombstone:
  search_tokens:
    - "DEC-DS-VANILLA-CSS-TOKENS"
    - "app/styles/tokens.css"
    - "app/styles/console.css"
  allowed_reasons:
    - path: "eidos/deltas/dlt-2026-011-add-react-router-operator-61f0.md"
      reason: "Historical applied SpecDelta recording the initial console implementation."
    - path: "eidos/deltas/dlt-2026-012-restructure-repository-c0b8.md"
      reason: "Historical applied SpecDelta recording the monorepo path relocation."
    - path: "eidos/deltas/dlt-2026-015-migrate-operator-73e0.md"
      reason: "Self-reference inside tombstone policy."
vcs:
  branch: main
  base_commit: 441b4aa4afc8ba32a5960a8d8cb166023bd6bd9d
---
# SpecDelta: Migrate Operator Console to Tailwind v4 and shadcn/ui with A11y and Perf Hardening

## Problem Statement
The initial Operator Console implementation (`apps/console/`) relied on hand-rolled CSS (`tokens.css`, `console.css`) that had diverged from `tokens.json`, failed WCAG 2.2 AA contrast in dark mode and muted text pairs, lacked keyboard/focus/Escape support on the ticket drawer, mobile sidebar, and contention SVG graph, lacked destructive confirmations, omitted `color-scheme` and `prefers-reduced-motion`, triggered unthrottled SSE revalidations with duplicate upstream RPCs, used full `<Form>` navigation for inline row mutations, and accepted invalid integers silently in form/JSON handlers.

## Proposed Specification Changes
- Modify `DS-FACTORY-CONSOLE` (`0.2.0`): replace `DEC-DS-VANILLA-CSS-TOKENS` with `DEC-DS-TAILWIND-V4-SHADCN`, sync `tokens.json` with WCAG 2.2 AA verified light/dark tokens, layout, shadows, and `comfortable`/`compact` density tokens, and document theme/motion ergonomics.
- Retire `apps/console/app/styles/tokens.css` and `apps/console/app/styles/console.css` into `apps/console/app/app.css` (`@import "tailwindcss";` + `@theme inline`).

## Implementation Plan
1. **Design Tokens & Build Setup**: Sync `eidos/design/systems/factory-console/tokens.json` and `system.md` (`DS-FACTORY-CONSOLE`); add Tailwind CSS v4 (`@tailwindcss/vite`), `radix-ui`, `class-variance-authority`, `clsx`, `tailwind-merge`, `@vitest/coverage-v8`, and `@testing-library/user-event` to `apps/console/package.json` (`components.json`, `vite.config.ts`, `vitest.config.ts`, `Dockerfile` copying `pnpm-workspace.yaml`, `app/app.css`, `app/lib/utils.ts`, `app/lib/validation.ts`).
2. **UI Primitives & Shell**: Add Radix-backed shadcn/ui primitives under `apps/console/app/components/ui/`, plus `StatusBadge`, `ConfirmActionButton`, `BlastRadiusPreview`, `SubmitTicketDrawer` (`Sheet` + dirty-draft guard), keyboard-accessible `LockContentionSvg`, depth-safe `WaveBisectTree`, `ConsoleSkeleton`, and `ConsoleErrorPanel` (`CNT-FACTORY-CONSOLE-WEB` covered via `DS-FACTORY-CONSOLE`; `## Public Surface` unchanged).
3. **Routes & Validation**: Migrate `root.tsx` (`theme-color`, density/theme init script), `console-layout.tsx` (skip link, mobile `Sheet`, density toggle, `shouldRevalidate`, debounced visibility-aware SSE refresh, degraded index-service alert), `login.tsx`, `mission-control.tsx`, `approvals.tsx`, `tickets.tsx` (repo filter, `useSubmit` preserving search text, ARIA table roles, `rAF` scroll, per-row `useFetcher`), `ticket-detail.tsx` (nested `ErrorBoundary`, intent-scoped pending state), `locks.tsx`, `waves.tsx` (pagination and `run_wave` trigger using `parseIntStrict` + `breakerOpen` guard), `audit.tsx`, and `api.blast-radius.ts` (`parseIntStrict` returning HTTP `400`).
4. **Tests & Verification**: Expand Vitest suite (`format-and-validation.test.ts`, `components.test.tsx`, `login.test.ts`, `routes.test.tsx`, keeping `session.server.test.ts` `INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE` intact); run `typecheck`, `test --coverage`, `build`, `eidos delta verify`, `eidos delta audit --strict`, adversarial diff review, `eidos delta apply`, and `eidos drift`.

## Non-Goals
- No changes to `CNT-FACTORY-CONSOLE-API`, `CTR-FACTORY-CONSOLE-API`, `INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE`, or backend Python packages.
- Self-hosting `IBM Plex` `.woff2` fonts is deferred (existing Google Fonts `preconnect` + `display=swap` preserved).
