---
type: design/system
id: DS-FACTORY-CONSOLE
title: "Eidos Factory Console Design System"
status: active
version: "0.2.0"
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
    decision: "Drive apps/console/ styling via Tailwind CSS v4 (@tailwindcss/vite + @theme inline in app/app.css) and Radix-backed shadcn/ui primitives (app/components/ui/) mapped directly to eidos/design/systems/factory-console/tokens.json semantic CSS variables."
    rationale: "Provides accessible, focus-trapped overlays (Sheet, AlertDialog), consistent Form/Field composition, density-mode CSS variables, and maintainable variant APIs (cva) while preserving the warm-stone light and carbon-slate dark Swiss Control Room palette."
    rejected_alternatives:
      - option: "Continue maintaining hand-rolled vanilla CSS stylesheet (console.css)"
        reason_rejected: "Custom drawer/modal lacked Escape, focus trap, scroll lock, and destructive confirmations, and manual stylesheet rules diverged from tokens.json."
      - option: "Adopt Tailwind v3 JS config with raw utility colors"
        reason_rejected: "Tailwind v4 CSS-first @theme inline binds cleanly to W3C CSS variables with zero JS config overhead and prevents raw palette drift."
---
# Design System: Eidos Factory Console Design System

## Visual Direction
High-density Swiss control-room telemetry interface using `IBM Plex Sans` for hierarchy and `IBM Plex Mono` with tabular numerals for SHAs, ticket IDs, contract hashes, token counts, and concurrency rungs. Both warm-stone light mode and carbon-slate dark mode use calibrated industrial cobalt, forest emerald, burnished amber, and crimson oxide semantic hues—never purple-on-dark or glowing borders.

## Accessibility & Density Guarantees
- **WCAG 2.2 AA Contrast**: All light/dark text-surface pairs meet ≥ 4.5:1 (`--ink-muted` darkened to `#565d68` light / lightened to `#949ead` dark; filled success/danger buttons use high-contrast foreground tokens `--tone-success-fg` / `--tone-danger-fg`; dark `--tone-danger` lightened to `#f27870`). Interactive control borders (`--border-strong`) meet ≥ 3.0:1 (WCAG 1.4.11).
- **Theme & Color Scheme**: `:root` sets `color-scheme: light`, `:root[data-theme="dark"]` sets `color-scheme: dark`, and `<meta name="theme-color">` stays synchronized with `--bg-canvas`.
- **Density Modes**: Supports `comfortable` (default) and `compact` (`data-density="compact"`) via CSS custom properties for padding and virtualized queue row height, persisted in `localStorage`.
- **Motion & Ergonomics**: Honors `@media (prefers-reduced-motion: reduce)`, sets `scroll-margin-top` for the sticky topbar (WCAG 2.4.11), applies `touch-action: manipulation` on interactive controls, and sets `overscroll-behavior: contain` on drawers, mobile sidebar, and scrollable data regions.
