---
type: design/screen
id: SCR-SETUP-WIZARD
title: "First-Boot Setup Wizard"
status: active
version: "0.1.0"
route: "/setup"
states:
  - name: incomplete
    description: "Three-step setup collecting factory name, initial repository, provider env var reference, and default model when setup_completed is false."
  - name: completed
    description: "Redirects directly to / when setup_completed is already true."
---
# Screen: First-Boot Setup Wizard

Standalone onboarding screen reached automatically when `setup_completed` is `false` (`INV-CONSOLE-WEB-SETUP-REDIRECT`). Collects only environment variable names (never raw secret values), enforces the backend concurrency ceiling, and assigns default provider/model values to starter agents via `POST /v1/setup/complete`.
