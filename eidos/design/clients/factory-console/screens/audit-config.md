---
type: design/screen
id: SCR-AUDIT-CONFIG
title: "Audit Stream & Factory Config"
status: active
version: "0.1.0"
route: "/audit"
states:
  - name: active
    description: "Filterable append-only audit_events stream, sanitized factory.yaml configuration inspector (env var names only), and DeltaArchiveWorkflow maintenance trigger."
---
# Screen: Audit Stream & Factory Config

Provides complete operational traceability over `audit_events`, read-only inspection of sanitized `factory.yaml` settings (`INV-CONSOLE-NO-SECRET-LEAKAGE`), and manual maintenance triggers (`DeltaArchiveWorkflow`).
