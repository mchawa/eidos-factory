---
type: agent/memory
id: MEM-PASS-O-NONBLOCK-WHEN-OPENING-SECRET-9318
title: Pass O_NONBLOCK when opening secret files before fstat
category: feedback
status: active
summary: Include os.O_NONBLOCK in os.open() flags before calling os.fstat(fd) and stat.S_ISREG(st.st_mode) in resolve_secret_file.
targets:
  entities:
    - CMP-SECURITY-GUARDS
  paths:
    - packages/factory-core/src/factory_core/security/github_app.py
verified_at: "2027-01-01"
verified_commit: db145884925d3a95a7ad8b8773f9af3eb4b3dc4b
---
# Memory: Pass O_NONBLOCK when opening secret files before fstat

## Guidance

Include os.O_NONBLOCK in os.open() flags before calling os.fstat(fd) and stat.S_ISREG(st.st_mode) in resolve_secret_file.

## Why

Without os.O_NONBLOCK, opening a FIFO inside a mounted secrets directory blocks indefinitely waiting for a writer.
