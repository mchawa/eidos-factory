---
type: design/screen
id: SCR-AUDIT-CONFIG
title: "Audit Stream & Factory Settings"
status: active
version: "0.2.0"
route: "/audit"
states:
  - name: active
    description: "Filterable append-only audit_events stream, sanitized PostgreSQL 18 settings inspector (env var names only) linking to /agents?tab=settings, and DeltaArchiveWorkflow maintenance trigger."
---
# Screen: Audit Stream & Factory Settings

Provides complete operational traceability over `audit_events`, read-only inspection of sanitized PostgreSQL 18 factory settings (`INV-CONSOLE-NO-SECRET-LEAKAGE`) with direct link to `/agents?tab=settings`, and manual maintenance triggers (`DeltaArchiveWorkflow`).
