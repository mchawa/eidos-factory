---
type: design/screen
id: SCR-SETUP-WIZARD
title: "First-Boot Setup Wizard"
status: active
version: "0.2.0"
route: "/setup"
states:
  - name: incomplete
    description: "Setup flow selecting deployment_mode ('Remote Index Only' index_only vs 'Full Software Factory' full), factory name, and initial repository; skips LLM provider/API-key/model fields when index_only is chosen and collects provider env var reference and default model when full is chosen."
  - name: completed
    description: "Redirects directly to /index when deployment_mode is index_only, or to / when deployment_mode is full and setup_completed is already true."
---
# Screen: First-Boot Setup Wizard

Standalone onboarding screen reached automatically when `setup_completed` is `false` (`INV-CONSOLE-WEB-SETUP-REDIRECT`). Allows operators to select `deployment_mode` between **Remote Index Only** (`index_only`, skipping LLM provider, API-key env var, and model inputs and redirecting to `/index` upon completion) and **Full Software Factory** (`full`, enforcing the backend concurrency ceiling and assigning default provider/model values to starter agents before redirecting to `/`). Collects only environment variable names (never raw secret values) and submits via `POST /v1/setup/complete`.
