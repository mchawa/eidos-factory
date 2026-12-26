---
type: design/system
id: DS-FACTORY-CONSOLE
title: "Eidos Factory Console Design System"
status: active
version: "0.1.0"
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
  - id: DEC-DS-VANILLA-CSS-TOKENS
    title: "Use W3C Design Tokens Over Vanilla CSS Custom Properties"
    decision: "Drive light and slate-dark themes in apps/console/app/styles/ from CSS custom properties aligned with eidos/design/systems/factory-console/tokens.json without introducing TailwindCSS."
    rationale: "Keeps the operator console styling transparent, deterministic, high-contrast, and free of utility-class bloat while matching Zensical's light/slate color ergonomics."
    rejected_alternatives:
      - option: "Adopt TailwindCSS + component library bundle"
        reason_rejected: "Adds build-layer indirection not requested by the maintainer and invites cliché dashboard styling."
---
# Design System: Eidos Factory Console Design System

## Visual Direction
High-density Swiss control-room telemetry interface using `IBM Plex Sans` for hierarchy and `IBM Plex Mono` with tabular numerals for SHAs, ticket IDs, contract hashes, token counts, and concurrency rungs. Both warm-stone light mode and carbon-slate dark mode use calibrated industrial cobalt, forest emerald, burnished amber, and crimson oxide semantic hues—never purple-on-dark or glowing borders.
