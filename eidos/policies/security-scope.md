---
type: product/policy
id: POL-SECURITY-SCOPE
title: "Security Scope, Trust Boundaries & Out-of-Scope Operating Envelope"
status: active
category: security
severity: blocking
decisions:
  - id: DEC-POL-SECURITY-SCOPE-SELF-HOSTED
    title: "Define eidos-factory Security Scope Around a Single-Org Self-Hosted TLS-Ingress Model"
    decision: "Treat eidos-factory as a single-organization self-hosted platform deployed behind operator-managed TLS ingress, where operator-controlled environment variables, container volume mounts, Helm/Compose/Kustomize manifests, pod-internal HTTP traffic, and unauthenticated /healthz, /readyz, and /metrics endpoints on service ports (internal-only on svc-embed and worker-indexer; restrictable at Ingress on api-index and web-console) are trusted infrastructure boundaries (subject to secret redaction in logs/errors/repr), while keeping all API-caller, token, repository-content, SSRF, portal-sandbox, and secret-partitioning boundaries fail-closed."
    rationale: "Prevents recurring false-positive security findings that treat cluster/host operators as untrusted network attackers or demand public multi-tenant SaaS controls on internal-only pods, while preserving strict defense-in-depth at every genuine untrusted input boundary."
    rejected_alternatives:
      - option: "Adopt an internet-facing multi-tenant SaaS threat model"
        reason_rejected: "Mismatches eidos-factory's self-hosted architecture and generates persistent false positives around pod-internal HTTP, internal metrics probes, and single-org isolation."
      - option: "Treat operator-controlled environment variables and container mounts as untrusted attacker inputs"
        reason_rejected: "An actor who can modify pod environment variables, mounted volumes, or Helm/Compose manifests already controls container execution; treating operator config as SSRF or path-traversal input creates false positives without adding meaningful security."
invariants:
  - id: INV-POL-SECURITY-SCOPE-TRUST-BOUNDARIES
    rule: "Operator control-plane, cloud, and proxy secret env vars (including DATABASE_URL, ADMIN_API_TOKEN, EMBED_INTERNAL_TOKEN, EMBED_UPSTREAM_API_KEY, EMBED_*, CONSOLE_*, PORTAL_*, S3_*, RUSTFS_*, POSTGRES_*, PG*, AWS_*, GOOGLE_*, AZURE_*, HTTP_PROXY/HTTPS_PROXY/NO_PROXY/ALL_PROXY, API_INDEX_*, and ADMIN_*) must remain blocked from API-supplied secret-env references (validate_secret_env_ref), redacted in logs/errors/repr, and partitioned to their owning containers in Compose and K8s manifests, and every active capability must bind POL-SECURITY-SCOPE so trust boundaries propagate via eidos context."
    test_binding: "tests/test_security_scope.py::test_security_scope_trust_boundaries"
---
# Policy: Security Scope, Trust Boundaries & Out-of-Scope Operating Envelope

This policy defines the authoritative **deployment trust model**, **in-scope security boundaries**, and **explicitly out-of-scope categories** for `eidos-factory` so security reviews, automated scanners, and adversarial diff audits focus on real, reachable vulnerabilities rather than false positives.

## 1. Deployment & Operating Envelope

`eidos-factory` is deployed as a **single-organization, self-hosted platform** (Docker Compose, Kustomize, or Helm) operating behind **operator-managed TLS termination** (Ingress controller, reverse proxy, or private VPN/mesh). All four services (`api-index:8081`, `svc-embed:8082`, `worker-indexer:8083`, `web-console:3000`) communicate over internal cluster/Docker networks constrained by Kubernetes `NetworkPolicies` and container-level secret partitioning.

## 2. Trust Actors & Privilege Boundaries

| Actor | Trust Level | Capabilities & Expected Security Boundary |
| :--- | :--- | :--- |
| **Cluster / Host Operator** | **Trusted** | Controls pod environment variables, mounted secret volumes, TLS Ingress, and Compose/Kustomize/Helm manifests. Operator configuration is trusted input (secret values must still be redacted from logs, errors, and `repr()`). |
| **Authenticated Factory Admin** (`role=admin` / `ADMIN_API_TOKEN`) | **Semi-trusted** | Manages repositories, credential profiles, discovery sources, tokens, and server settings. Must **never** be able to exfiltrate control-plane operator secrets (`validate_secret_env_ref` / `validate_secret_file_ref`), escape `ALLOWED_SECRET_FILE_DIRS`, or reach cloud metadata endpoints (`169.254.169.254`, `fd00:ec2::/64`). |
| **Scoped Read-Token Client** (`role=read`) | **Untrusted outside granted repos** | Authenticated via SHA-256 hashed Bearer tokens; must fail closed (`403`) on unauthorized repositories before repository lookup and obey per-token `POST /v1/embed` rate limits and payload caps. |
| **Repository Content / Branch & PR Authors** | **Untrusted** | Git repositories, branch names, `eidos/` files, portal HTML/SVG bundles, and webhook payloads are untrusted for path traversal, symlink escapes, Git protocol/flag injection, ReDoS, and XSS (`CSP: sandbox allow-scripts` opaque `null` origin). |
| **Unauthenticated Network Caller** | **Untrusted** | Can reach only intentionally unauthenticated ingress routes (`/login`, HMAC-verified webhook endpoints, signed stateless portal ticket routes, and—unless restricted at Ingress—`/healthz`, `/readyz`, and `/metrics` on Ingress-exposed services). |

## 3. In-Scope Security Boundaries (Fail-Closed)

All existing defense-in-depth controls remain strictly **in scope** and enforced by `INV-*` tests:

- **Control-plane secret isolation & redaction**: `validate_secret_env_ref` hard denylist (`DATABASE_URL`, `ADMIN_API_TOKEN`, `ADMIN_*`, `API_INDEX_*`, `EMBED_*`, `CONSOLE_*`, `PORTAL_*`, `S3_*`, `RUSTFS_*`, `POSTGRES_*`, `PG*`, `AWS_*`, `GOOGLE_*`, `AZURE_*`, `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`/`ALL_PROXY`, `EIDOS_*`, `INDEXER_*`, `KUBERNETES_*`, etc.), `validate_secret_file_ref` confinement to `ALLOWED_SECRET_FILE_DIRS`, per-pod secret partitioning, and scrubbing raw/URL-encoded secrets from logs, errors, and `repr()`.
- **Authentication, authorization & session integrity**: SHA-256 token hashing, constant-time comparisons, repo-scoped `403` enforcement, Web Console AEAD (`HKDF-SHA256` + `AES-256-GCM`) `HttpOnly; SameSite=Strict` cookies, open-redirect prevention, and HMAC webhook/portal-ticket verification.
- **SSRF, ReDoS & redirect safety on untrusted/API-supplied URLs**: Blocking `file://`, cloud metadata hosts and subdomains (`169.254.169.254`, `fd00:ec2::/64`, `*.metadata.google.internal`, `*.metadata.goog`, `*.metadata.azure.com`, `*.metadata.ec2.internal`, `*.instance-data*`), RFC 2765 SIIT `::ffff:0:0:0/96`, IPv4 broadcast `255.255.255.255`, non-canonical IPs, CGNAT/private/loopback hosts (unless explicitly opted in), `follow_redirects=False` on authenticated HTTP clients (`embed_proxy`, `openai_compat`, discovery, GitHub App token exchange), and static ReDoS rejection (`validate_safe_regex`).
- **Filesystem, portal & dependency isolation**: Symlink/traversal rejection on mirrors, model caches, and portal builds; opaque `null`-origin CSP sandboxing for portal HTML/SVG; and zero LLM SDKs (`POL-ZERO-LLM-SDKS`).

## 4. Explicitly Out of Scope (Non-Bugs & False-Positive Exclusions)

Findings whose **only** reachable exploit path depends on any of the following are **out of scope** and should not be filed as security bugs:

1. **Operator-controlled environment variables, container mounts, and Helm/Compose/Kustomize manifests treated as attacker inputs**:
   - An operator who controls container env vars (`DATABASE_URL`, `S3_ENDPOINT_URL`, `EMBED_SERVICE_URL`, `EMBED_UPSTREAM_URL`, `EMBED_UPSTREAM_API_KEY`, `EIDOS_SEMANTIC_MODEL_DIR`, `ALLOWED_SECRET_ENVS`, `INDEXER_WORK_DIR`, etc.), mounted volumes, or deployment manifests already owns the runtime environment.
   - Treating operator-configured URLs or directory paths as SSRF, arbitrary file read/write, or command-injection vectors is out of scope. *(Accidental secret leakage of operator env vars into logs/errors/`repr()`, or allowing API callers to select control-plane env vars via `token_env`/`webhook_secret_env`, remains strictly **in scope**.)*
2. **Plain HTTP on pod-internal service ports behind operator TLS ingress**:
   - Services listen on plain HTTP internally (`:8081`, `:8082`, `:8083`, `:3000`, internal RustFS `:9000`, PostgreSQL `:5432`) because TLS termination is delegated to the operator's Ingress controller or reverse proxy. Reporting missing in-process TLS on internal pod listeners is out of scope.
3. **Unauthenticated `/healthz`, `/readyz`, and `/metrics` endpoints on service ports**:
   - Health, readiness, and Prometheus metrics endpoints are intentionally unauthenticated on pod ports for Kubernetes kubelet probes and internal scrapers. `svc-embed:8082` and `worker-indexer:8083` are never exposed via Ingress and remain isolated by `NetworkPolicies`; on Ingress-exposed `api-index:8081` and `web-console:3000`, operators should restrict Ingress path prefixes (e.g., `/v1/` and `/webhooks/`) or block `/metrics` at the reverse proxy if metrics must remain strictly internal-only.
4. **Multi-tenant SaaS customer isolation**:
   - `eidos-factory` is scoped to a single organization per deployment; lack of cross-tenant billing, database-per-tenant, or mutually untrusted multi-org isolation is out of scope.

## 5. Reviewer & Scanner Triage Rule

During adversarial diff reviews, security audits, or automated scanner triage, every candidate `[BLOCKER]` or `[WARNING]` must demonstrate a **concrete, reachable trigger path** crossing an in-scope trust boundary in Section 2–3. Dismiss findings relying solely on Section 4 assumptions with a citation to `POL-SECURITY-SCOPE`.
