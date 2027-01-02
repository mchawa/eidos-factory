---
type: delta/mutation
id: DLT-2027-005-ESTABLISH-FORMAL-E8E5
title: "Establish formal security scope policy and trust boundaries"
status: applied
intent:
  kind: enabler
  motivation: "Codify eidos-factory's single-org self-hosted TLS-ingress threat model, trust actors, in-scope security boundaries, and explicit out-of-scope exclusions (operator-controlled env vars/mounts/manifests beyond secret redaction, pod-internal HTTP, internal probes/metrics) in POL-SECURITY-SCOPE and documentation to eliminate recurring false-positive security findings without relaxing any real untrusted boundary."
mutations:
  - operation: add
    target: POL-SECURITY-SCOPE
    details: "Create blocking security policy defining the single-org self-hosted TLS-ingress trust model, actor boundaries, in-scope fail-closed controls, explicit out-of-scope false-positive exclusions, and INV-POL-SECURITY-SCOPE-TRUST-BOUNDARIES."
    expect:
      frontmatter:
        status: "active"
        category: "security"
        severity: "blocking"
        invariants.id:
          - "INV-POL-SECURITY-SCOPE-TRUST-BOUNDARIES"
        decisions.id:
          - "DEC-POL-SECURITY-SCOPE-SELF-HOSTED"
      body:
        contains:
          - "Explicitly Out of Scope"
          - "Operator-controlled environment variables"
  - operation: add
    target: INV-POL-SECURITY-SCOPE-TRUST-BOUNDARIES
    details: "Bind INV-POL-SECURITY-SCOPE-TRUST-BOUNDARIES to tests/test_security_scope.py::test_security_scope_trust_boundaries."
    expect:
      frontmatter:
        rule: "EMBED_UPSTREAM_API_KEY"
        test_binding: "tests/test_security_scope.py::test_security_scope_trust_boundaries"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Reference POL-SECURITY-SCOPE and operator-env/mount/pod-internal-HTTP trust boundaries directly in the System Operating Envelope."
    expect:
      body:
        contains:
          - "POL-SECURITY-SCOPE"
          - "Single-organization self-hosted deployment"
  - operation: modify
    target: CMP-SECURITY-GUARDS
    details: "Extend control-plane secret-env denylist in guards.py to include EMBED_UPSTREAM_API_KEY and the EMBED_ prefix."
    expect:
      body:
        contains:
          - "EMBED_UPSTREAM_API_KEY"
          - "EMBED_"
  - operation: modify
    target: CAP-DISTRIBUTED-INDEXING
    details: "Bind eidos/policies/security-scope.md in business.policies (1.2.1)."
    expect:
      frontmatter:
        version: "1.2.1"
        business.policies:
          - "eidos/policies/security-scope.md"
  - operation: modify
    target: CAP-OPERATOR-WEB-CONSOLE
    details: "Bind eidos/policies/security-scope.md in business.policies (1.3.1)."
    expect:
      frontmatter:
        version: "1.3.1"
        business.policies:
          - "eidos/policies/security-scope.md"
  - operation: modify
    target: CAP-SNAPSHOT-DISTRIBUTION
    details: "Bind eidos/policies/security-scope.md in business.policies (1.2.1)."
    expect:
      frontmatter:
        version: "1.2.1"
        business.policies:
          - "eidos/policies/security-scope.md"
  - operation: modify
    target: CAP-WARM-EMBEDDING-POOL
    details: "Bind eidos/policies/security-scope.md in business.policies (1.2.1)."
    expect:
      frontmatter:
        version: "1.2.1"
        business.policies:
          - "eidos/policies/security-scope.md"
vcs:
  branch: main
  base_commit: 7896c57e6e6de891edeb85f1e62a3bf1541dbee7
---
# SpecDelta: Establish formal security scope policy and trust boundaries

## Problem Statement
Security reviews and automated scanners frequently flag false positives in `eidos-factory` by treating operator-controlled environment variables, container mounts, deployment manifests, pod-internal HTTP listeners, or internal-only `/healthz`/`/readyz`/`/metrics` endpoints as untrusted attacker inputs. Formalizing the project's single-organization self-hosted trust model in `POL-SECURITY-SCOPE` and security documentation establishes a clear, verifiable boundary for both human reviewers and Eidos-guided AI agents.

## Proposed Specification Changes
- Add `POL-SECURITY-SCOPE` (`eidos/policies/security-scope.md`) with `DEC-POL-SECURITY-SCOPE-SELF-HOSTED` and `INV-POL-SECURITY-SCOPE-TRUST-BOUNDARIES`.
- Bind `eidos/policies/security-scope.md` across all four active capabilities (`CAP-DISTRIBUTED-INDEXING` `1.2.1`, `CAP-OPERATOR-WEB-CONSOLE` `1.3.1`, `CAP-SNAPSHOT-DISTRIBUTION` `1.2.1`, `CAP-WARM-EMBEDDING-POOL` `1.2.1`) so `eidos context` automatically propagates security scope everywhere.
- Reference `POL-SECURITY-SCOPE` in `SYS-EIDOS-FACTORY` (`eidos/system.md`) Operating Envelope.
- Harden `CMP-SECURITY-GUARDS` (`packages/factory-core/src/factory_core/security/guards.py`) by adding `EMBED_UPSTREAM_API_KEY` and `EMBED_` to the control-plane secret-env denylist.

## Implementation Plan
1. **Policy & Living Specs**: Author `eidos/policies/security-scope.md` (`POL-SECURITY-SCOPE`), update `eidos/system.md` (`SYS-EIDOS-FACTORY`), `eidos/architecture/components/security-guards.md` (`CMP-SECURITY-GUARDS`), and bind `eidos/policies/security-scope.md` on all four active `CAP-*` specs.
2. **Control-Plane Secret Guard & Invariant Test**:
   - Add `EMBED_UPSTREAM_API_KEY` and `EMBED_` to `packages/factory-core/src/factory_core/security/guards.py` and `packages/factory-core/tests/test_security.py` (`CMP-SECURITY-GUARDS`), and mirror both in `apps/web-console/app/lib/validation.ts` + `apps/web-console/tests/bulk-import-and-validation.test.ts` (body-only; no spec mutation).
   - Hide control-plane secrets from `repr()` (and enable `hide_input_in_errors=True` on Pydantic settings models) across `apps/svc-embed/src/svc_embed/config/settings.py`, `apps/api-index/src/api_index/config/settings.py`, `apps/worker-indexer/src/worker_indexer/config/settings.py`, `packages/factory-core/src/factory_core/storage/s3.py`, and `packages/factory-core/src/factory_core/storage/sigv4.py`, plus pass explicit `follow_redirects=False` in `apps/api-index/src/api_index/services/embed_proxy.py` (body-only; no spec mutation).
   - Add `tests/test_security_scope.py::test_security_scope_trust_boundaries` (`INV-POL-SECURITY-SCOPE-TRUST-BOUNDARIES`) verifying control-plane env denylisting, `repr()` redaction across all settings/storage models, Compose + K8s secret partitioning, `NetworkPolicy` peer/port isolation, and `POL-SECURITY-SCOPE` capability wiring.
3. **Documentation**: Add Security Scope & Trust Boundaries section to `docs/src/explanation/security.md` (covered via `POL-SECURITY-SCOPE` / `SYS-EIDOS-FACTORY`).
4. **Verification**: Run `ruff check`, `ruff format --check`, `ty check`, `pytest`, `zensical build --strict`, `eidos delta verify`, adversarial diff review, `eidos delta apply`, and post-apply `eidos drift --uncommitted --json`.

## Non-Goals
- No root `SECURITY.md` file (per user preference: Eidos policy and docs only).
- No weakening of any existing SSRF, secret-env denylist, token auth, AEAD cookie, or portal CSP sandbox control.
