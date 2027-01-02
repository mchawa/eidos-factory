---
type: product/capability
id: CAP-OPERATOR-WEB-CONSOLE
title: "Operator Web Console, Admin API & Deployment Isolation"
domain: DOM-REMOTE-INDEXING
status: active
version: "1.3.1"

business:
  personas:
    - eidos/personas/factory-operator.md
  policies:
    - eidos/policies/zero-llm-sdks.md
    - eidos/policies/security-scope.md

experience:
  clients:
    - CLT-FACTORY-CONSOLE
  design_systems:
    - DS-FACTORY-CONSOLE
  screens:
    - SCR-LOGIN
    - SCR-REMOTE-INDEX
    - SCR-JOBS-QUEUE
    - SCR-API-TOKENS
    - SCR-SERVER-SETTINGS
  flows:
    - FLOW-REPO-ONBOARDING-INDEX
    - FLOW-TOKEN-PROVISIONING

technical:
  containers:
    - "CNT-WEB-CONSOLE"
    - "CNT-API-INDEX"
    - "CNT-FACTORY-OBSERVABILITY"
  components:
    - "CMP-API-INDEX-APP"
    - "CMP-OBSERVABILITY-METRICS"
  contracts:
    - "CTR-API-INDEX"
  invariants:
    - id: INV-API-ADMIN-BULK-AUDIT-NO-SECRETS
      rule: "All /v1/admin/* endpoints on api-index must require admin role (read tokens rejected 403), support atomic bulk repo upsert (up to 500 repos with HTTPS-only clone_url and secret-env denylist), record append-only audit_events on every mutation, expose only env-var names, reject admin+selected_repos (400), and reveal plaintext API tokens strictly once on creation."
      test_binding: "apps/api-index/tests/test_admin_api.py::test_admin_role_guard_bulk_upsert_audit_and_token_reveal_once"
    - id: INV-API-DISCOVERY-SOURCES-CRUD-AND-GUARDS
      rule: "All /v1/admin/discovery-sources endpoints must require admin role, store strictly uppercase env-var secret refs validated against denylist and ALLOWED_SECRET_ENVS, validate SSRF-hardened api_base_url and ReDoS-safe include/exclude regexes, reject duplicate (forge, org_or_group) with 409, preserve repos/snapshots/audit_events on delete, queue sync requests with 202, and record audit_events on every mutation."
      test_binding: "apps/api-index/tests/test_discovery_sources_api.py::test_discovery_sources_crud_validation_audit_and_sync"
    - id: INV-API-FORGE-CREDENTIALS-ISOLATION
      rule: "All /v1/admin/credentials endpoints managing forge_credentials must require admin role, store zero raw tokens or PEMs (only env-var or allowed secret-file refs), enforce forge immutability and DB CHECK constraints for pat vs github_app XOR, reject duplicate names and deletes of in-use profiles with 409 (ON DELETE RESTRICT), enforce mutual exclusivity and forge match between credential_profile_id and inline token_env/github_app_* on repos and discovery_sources, validate discovery_sources.webhook_token_env against denylist/allowlist, record secret-free audit_events, and omit credential_profile_id and all internal credential refs from GET /v1/repos."
      test_binding: "apps/api-index/tests/test_credentials_api.py::test_forge_credentials_crud_isolation_exclusivity_and_restrict"
    - id: INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK
      rule: "apps/web-console must fail closed when CONSOLE_SESSION_SECRET is unset or <32 chars, seal admin sessions in HKDF+AES-256-GCM HttpOnly SameSite=Strict cookies (__Host- prefixed when secure, first-match-wins cookie parsing) with fresh IV and exp, enforce same-origin CSRF checks (Sec-Fetch-Site or Origin) on all mutating POST actions, enforce POST-only /logout (Expires=epoch clearing both host and legacy cookies) and auto-clear on upstream 401/403, emit global Cache-Control: no-store and security headers on console responses, block // redirect bypasses after URL normalization, and never expose tokens to browser JS or eidos.yaml snippets."
      test_binding: "apps/web-console/tests/session.server.test.ts::test_session_cookie_security_redirect_guard_and_no_token_leak"
    - id: INV-WEB-CONSOLE-ROUTES-AND-WORKFLOWS
      rule: "apps/web-console routes (/, /jobs, /tokens, /settings, /healthz) must talk directly to api-index /v1/admin/* supporting bulk JSON/YAML repo import (preserving HTTP 400 per-item errors), Rebuild Now, job retry/cancel, paginated/filtered scoped token create/reveal-once (Cache-Control: no-store)/revoke, and settings/credentials/discovery-sources/health/audit inspection, retaining ConsoleLayout shell on child loader 503 errors."
      test_binding: "apps/web-console/tests/routes.test.tsx::test_console_repos_bulk_import_jobs_tokens_and_settings"
    - id: INV-WEB-CONSOLE-PORTAL-PROXY-ISOLATION
      rule: "apps/web-console /repos/:repoId/portal must require an authenticated admin session and redirect to /portal/:ticket/ without exposing bearer tokens, server.mjs must redact /portal/:ticket paths from access logs, and /portal/:ticket/* must strip Cookie/Authorization/Set-Cookie, reject non-GET and encoded traversal, rewrite HTML Content-Security-Policy with sandbox allow-scripts (never allow-same-origin/forms/top-navigation/popups, only trusting X-Forwarded-* when CONSOLE_TRUST_PROXY_HEADERS=true), enforce strict sandbox CSP (no allow-scripts/allow-same-origin) plus X-Frame-Options: DENY on image/svg+xml, and show Open Portal links, portal_warning, and portal_enabled toggles."
      test_binding: "apps/web-console/tests/routes.test.tsx::test_portal_open_proxy_isolation_and_ui_controls"
    - id: INV-WEB-CONSOLE-PORTAL-HISTORY-AND-BRANCH-LINKS
      rule: "apps/web-console /repos/:repoId/portal must validate optional ?branch= and ?sha= (returning nosniff/no-store 400 on invalid inputs) and forward them into createPortalTicket; /repos/:repoId/snapshots must require an admin session, return 405 on writes, and proxy GET /v1/repos/{repo_id}/snapshots on demand with Cache-Control: no-store; and / must show per-branch Open Portal links on non-default branch rows plus an on-demand Portal History sheet with branch filtering and commit-pinned portal links."
      test_binding: "apps/web-console/tests/routes.test.tsx::test_portal_branch_links_snapshots_route_and_history_sheet"
    - id: INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION
      rule: "Dockerfiles, .dockerignore, split Docker Compose stacks (docker-compose.infra.yml with hardened UID 70 read-only PostgreSQL 18 and pinned rustfs/rustfs:1.1.0 UID 10001 :9000/:9001 plus docker-compose.apps.yml with migrate-api-index, migrate-worker-indexer, and 4 stateless services with healthchecks, mem_limit, bounded 5 GiB /work tmpfs, S3_AUTO_CREATE_BUCKET, zero cross-file depends_on, optional EMBED_BACKEND defaulting to harrier and EMBED_UPSTREAM_*/EMBED_*_PREFIX passthrough with zero :? strictly on svc-embed, zero EMBED_UPSTREAM_API_KEY exposure to any other service, and zero webhook secrets on worker-indexer), app-root openapi.yaml contracts, per-service apps/{api-index,worker-indexer}/alembic/{alembic.ini,migrations/} (zero raw .sql files), executable apps/{api-index,worker-indexer}/scripts/{migrate.sh,makemigrations.sh} plus apps/{svc-embed,web-console}/scripts/.gitkeep, per-service config/.env.example templates, Kustomize manifests (Deployments with svc-embed startupProbe/preStop/45s terminationGracePeriodSeconds and non-optional Harrier S3 secrets, HPA, PDB, NetworkPolicies with monitoring scraper rule on svc-embed-ingress and restricted worker-indexer-ingress, split migrate and model-seed Jobs with activeDeadlineSeconds/ttlSecondsAfterFinished, pinned rustfs/rustfs:1.1.0 StatefulSet, and external-s3 overlay with explicit target+namespace patches, S3_AUTO_CREATE_BUCKET=false, and zero dangling object-storage rules), Helm chart (values.schema.json + Kustomize parity), and CI/release workflows (pinned prek, docs ruff, k8s-manifests kustomize/helm/kubeconform, worker-indexer zero-ML smoke check, gated release.yml, dependabot.yml) must invoke /app/apps/{api-index,worker-indexer}/scripts/migrate.sh for migrations (omitting makemigrations.sh from runtime images), python -m {api_index,svc_embed,worker_indexer} for Python runtimes, and node ./server.mjs ./build/server/index.js for web-console, enforce non-root UIDs, read-only root filesystems, root-owned /app across all 4 images (and /opt/eidos on worker-indexer), direct ONNX runtime in svc-embed (zero eidos-ai or /opt/eidos), pinned plain eidos-ai==1.4.0 in /opt/eidos on worker-indexer, zero DATABASE_URL or [db] extra on svc-embed and web-console, and strict NetworkPolicy isolation."
      test_binding: "tests/test_deploy_manifests.py::test_compose_and_kustomize_manifests_valid_and_isolated"
---
# Capability: Operator Web Console, Admin API & Deployment Isolation

## Job To Be Done (JTBD)
Equip [`PER-FACTORY-OPERATOR`](../../../personas/factory-operator.md) with a fast, hardened React Router v8 SSR Web Console (`CNT-WEB-CONSOLE`, `CLT-FACTORY-CONSOLE`) wired directly to `CNT-API-INDEX` `/v1/admin/*`, Prometheus `/metrics` telemetry (`CNT-FACTORY-OBSERVABILITY`), and production-hardened Docker Compose and Kustomize deployment manifests using direct `python -m` service entrypoints.

## Active Invariants
- `INV-API-ADMIN-BULK-AUDIT-NO-SECRETS`
- `INV-API-DISCOVERY-SOURCES-CRUD-AND-GUARDS`
- `INV-API-FORGE-CREDENTIALS-ISOLATION`
- `INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK`
- `INV-WEB-CONSOLE-ROUTES-AND-WORKFLOWS`
- `INV-WEB-CONSOLE-PORTAL-PROXY-ISOLATION`
- `INV-WEB-CONSOLE-PORTAL-HISTORY-AND-BRANCH-LINKS`
- `INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION`
