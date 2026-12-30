---
type: design/system
id: DS-FACTORY-CONSOLE
title: "Eidos Factory Console Design System"
status: active
version: "1.0.0"
brand_name: "Eidos Factory"
tokens:
  spec_format: w3c_design_tokens
  manifest: tokens.json
theme_capabilities:
  color_modes:
    - light
    - dark
  density_modes:
    - comfortable
    - compact
decisions:
  - id: DEC-DS-TAILWIND-V4-SHADCN
    title: "Use Tailwind CSS v4 and shadcn/ui Primitives Mapped to W3C Design Tokens"
    decision: "Drive apps/web-console/ styling via Tailwind CSS v4 (@tailwindcss/vite + @theme inline in app/app.css) and Radix-backed shadcn/ui primitives (app/components/ui/) mapped directly to eidos/design/systems/factory-console/tokens.json semantic CSS variables."
    rationale: "Provides accessible focus-trapped overlays (Sheet, AlertDialog), consistent Form/Field composition, density-mode CSS variables, and maintainable variant APIs (cva) while preserving the warm-stone light and carbon-slate dark Swiss Control Room palette."
    rejected_alternatives:
      - option: "Maintain hand-rolled vanilla CSS stylesheets"
        reason_rejected: "Custom drawers and dialogs lacked Escape, focus trap, scroll lock, and destructive confirmations, and drifted from tokens.json."
      - option: "Adopt raw utility colors without W3C semantic CSS variables"
        reason_rejected: "Breaks light/dark contrast guarantees and prevents token-driven theme parity."
---
# Design System: Eidos Factory Console Design System

## Visual Direction
High-density Swiss control-room telemetry interface for `apps/web-console/` using `IBM Plex Sans` for hierarchy and `IBM Plex Mono` with tabular numerals for commit SHAs, snapshot byte sizes, job durations, token prefixes, and queue metrics. Both warm-stone light mode and carbon-slate dark mode use calibrated industrial cobalt, forest emerald, burnished amber, and crimson oxide semantic hues.

## Accessibility & Density Guarantees
- **WCAG 2.2 AA Contrast**: All light/dark text-surface pairs meet >= 4.5:1, and interactive control borders (`--border-strong`) meet >= 3.0:1 (WCAG 1.4.11).
- **Theme & Color Scheme**: `:root` sets `color-scheme: light`, `:root[data-theme="dark"]` sets `color-scheme: dark`, and `<meta name="theme-color">` stays synchronized with `--bg-canvas`.
- **Density Modes**: Supports `comfortable` (default) and `compact` (`data-density="compact"`) via CSS custom properties persisted in `localStorage`.
- **Motion & Ergonomics**: Honors `@media (prefers-reduced-motion: reduce)`, sets `scroll-margin-top` for the sticky topbar (WCAG 2.4.11), applies `touch-action: manipulation` on interactive controls, and sets `overscroll-behavior: contain` on drawers, mobile sidebar, and scrollable tables.
