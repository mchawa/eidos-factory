---
type: design/client
id: CLT-FACTORY-CONSOLE
title: "Eidos Factory Operator Web Console Client"
status: active
version: "1.0.0"
platform: web
design_system: DS-FACTORY-CONSOLE
container: CNT-WEB-CONSOLE
screens:
  - SCR-LOGIN
  - SCR-REMOTE-INDEX
  - SCR-JOBS-QUEUE
  - SCR-API-TOKENS
  - SCR-SERVER-SETTINGS
flows:
  - FLOW-REPO-ONBOARDING-INDEX
  - FLOW-TOKEN-PROVISIONING
decisions:
  - id: DEC-CLT-DIRECT-ADMIN-API-BFF
    title: "Connect React Router v8 SSR Web Console Directly to api-index /v1/admin/*"
    decision: "Implement the operator UI in apps/web-console/ using React Router v8 framework mode (server loaders, server actions, stateless HKDF+AES-256-GCM HttpOnly SameSite=Strict session cookies) talking directly to CNT-API-INDEX /v1/admin/* over the internal network."
    rationale: "Keeps admin tokens strictly server-side behind encrypted cookies, eliminates redundant proxy services, scales horizontally with zero session store, and supports both bootstrap ADMIN_API_TOKEN and DB-managed admin tokens."
    rejected_alternatives:
      - option: "Route UI calls through a separate backend-for-frontend API service"
        reason_rejected: "Adds deployment complexity and duplicates auth, validation, and audit logic already owned by CNT-API-INDEX."
      - option: "Store Bearer tokens in browser localStorage inside a client-only SPA"
        reason_rejected: "Exposes admin credentials to browser JavaScript."
---
# Client: Eidos Factory Operator Web Console Client

## Platform Scope
Full-stack React Router v8 SSR web application (`apps/web-console/`) serving [`PER-FACTORY-OPERATOR`](../../../personas/factory-operator.md). Authenticates directly against `CNT-API-INDEX` (`/v1/admin/overview`), seals admin credentials inside stateless HKDF-SHA256 + AES-256-GCM `HttpOnly; SameSite=Strict` cookies (`INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK`), and never exposes admin tokens to browser JavaScript.
