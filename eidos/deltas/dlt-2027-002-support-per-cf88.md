---
type: delta/mutation
id: DLT-2027-002-SUPPORT-PER-CF88
title: Support Per-Branch Portals and Historical Portal Browsing
status: applied
intent:
  kind: feature
  motivation: "Enable operators and authorized API clients to list retained per-branch/historical snapshots without leaking internal storage keys and open branch- or commit-pinned Eidos Portal bundles securely."
mutations:
  - operation: modify
    target: CMP-API-INDEX-REPOSITORY
    details: "Extend list_snapshots with optional branch and has_portal filters and [1, 100] limit clamping."
    expect:
      body:
        contains:
          - "list_snapshots"
          - "has_portal"
  - operation: modify
    target: CMP-API-INDEX-APP
    details: "Extend PortalTicketRequest (branch, sha='latest'), GET /v1/repos/{repo_id}/portal* (?branch=&sha= preserving query params on trailing-slash 302), add GET /v1/repos/{repo_id}/snapshots using serialize_snapshot_history_item (omitting portal_prefix and object keys), and expose has_portal in serialize_snapshot."
    expect:
      body:
        contains:
          - "serialize_snapshot_history_item"
          - "has_portal"
  - operation: modify
    target: CTR-API-INDEX
    details: "Bump CTR-API-INDEX and apps/api-index/openapi.yaml to 1.2.0 with GET /v1/repos/{repo_id}/snapshots, branch/sha query/body support on portal endpoints, branch/portal_built_at on PortalTicketResponse, and has_portal on SnapshotSummary."
    expect:
      frontmatter:
        version: "1.2.0"
      body:
        contains:
          - "/v1/repos/{repo_id}/snapshots"
          - "has_portal"
  - operation: modify
    target: CNT-WEB-CONSOLE
    details: "Add listRepoSnapshots on ApiIndexClient, validateSnapshotSha helper, authenticated /repos/:repoId/snapshots resource route (405 on writes), and validated ?branch=&sha= forwarding in /repos/:repoId/portal."
    expect:
      body:
        contains:
          - "listRepoSnapshots"
          - "validateSnapshotSha"
          - "repos/:repoId/snapshots"
  - operation: modify
    target: SCR-REMOTE-INDEX
    details: "Bump SCR-REMOTE-INDEX to 1.2.0 with per-branch Open Portal links and an on-demand Portal History sheet backed by /repos/:repoId/snapshots."
    expect:
      frontmatter:
        version: "1.2.0"
      body:
        contains:
          - "Portal History"
          - "has_portal"
  - operation: modify
    target: CAP-SNAPSHOT-DISTRIBUTION
    details: "Bump CAP-SNAPSHOT-DISTRIBUTION to 1.2.0 and bind INV-API-PORTAL-BRANCH-HISTORY-PINNING."
    expect:
      frontmatter:
        version: "1.2.0"
        technical.invariants.id:
          - "INV-API-PORTAL-BRANCH-HISTORY-PINNING"
      body:
        contains:
          - "INV-API-PORTAL-BRANCH-HISTORY-PINNING"
  - operation: add
    target: INV-API-PORTAL-BRANCH-HISTORY-PINNING
    details: "Bind branch/SHA portal resolution, ticket pinning isolation, and private-path-free snapshot history listing."
    expect:
      frontmatter:
        rule: "portal_prefix"
        test_binding: "apps/api-index/tests/test_portal.py::test_portal_branch_history_and_ticket_pinning_isolation"
  - operation: modify
    target: CAP-OPERATOR-WEB-CONSOLE
    details: "Bump CAP-OPERATOR-WEB-CONSOLE to 1.2.0 and bind INV-WEB-CONSOLE-PORTAL-HISTORY-AND-BRANCH-LINKS."
    expect:
      frontmatter:
        version: "1.2.0"
        technical.invariants.id:
          - "INV-WEB-CONSOLE-PORTAL-HISTORY-AND-BRANCH-LINKS"
      body:
        contains:
          - "INV-WEB-CONSOLE-PORTAL-HISTORY-AND-BRANCH-LINKS"
  - operation: add
    target: INV-WEB-CONSOLE-PORTAL-HISTORY-AND-BRANCH-LINKS
    details: "Bind validated ?branch=&sha= launcher forwarding, authenticated /repos/:repoId/snapshots route, per-branch portal links, and on-demand Portal History sheet."
    expect:
      frontmatter:
        rule: "Portal History"
        test_binding: "apps/web-console/tests/routes.test.tsx::test_portal_branch_links_snapshots_route_and_history_sheet"
---
# SpecDelta: Support Per-Branch Portals and Historical Portal Browsing

## Problem Statement
Repositories track multiple branches and retain historical snapshots with immutable RustFS/S3 Eidos Portal bundles (`portals/repo-{id}/{commit_sha}/`), yet `api-index` portal routes and tickets currently resolve only the default branch latest snapshot (or an unbranched commit SHA), there is no lightweight client/operator snapshot history endpoint omitting internal bucket keys, and `web-console` lacks per-branch portal launchers and a historical portal browser. No Alembic schema migration is needed because `snapshots` already stores `branch`, `commit_sha`, `portal_prefix`, `portal_built_at`, `portal_warning`, `is_latest`, and `built_at`.

## Non-Goals
- No changes to `worker-indexer`, `svc-embed`, `factory-core`, database migrations, or `portal-proxy.ts` CSP sandbox rules (covered as unchanged).
- No separate `/v1/admin/repos/{repo_id}/snapshots` duplicate route because `web-console` session admin tokens satisfy `readOrAdminBearer` on `GET /v1/repos/{repo_id}/snapshots`.
- No changes to `PortalTicketSigner` token format or secret derivation (`ticket` continues to bind `(repo_id, portal_prefix, commit_sha, expires_at)`).

## Proposed Specification Changes
- `CMP-API-INDEX-REPOSITORY`: `list_snapshots(repo_id, *, branch=None, has_portal=None, limit=50)` filters optionally by branch and non-empty `portal_prefix`, orders `(built_at DESC, id DESC)`, and clamps `limit` to `[1, 100]`.
- `CMP-API-INDEX-APP`:
  - `PortalTicketRequest` accepts optional `branch` (validated via `validate_branch_name`) and `sha` (`"latest"` or 7..64 hex chars); returns `branch` and `portal_built_at` alongside existing fields.
  - `GET /v1/repos/{repo_id}/portal` and `GET /v1/repos/{repo_id}/portal/{asset_path}` accept optional `?branch=` and `?sha=`, preserving validated query parameters on trailing-slash `302` redirects.
  - `GET /v1/repos/{repo_id}/snapshots` (`readOrAdminBearer`, `require_repo_access` before repo lookup, `404` on missing/disabled repo, `Cache-Control: no-store`) accepts `?branch=`, `?has_portal=true|false`, `?limit=1..100` (default `25`) and returns `repo_id`, `default_branch`, `items` (omitting `portal_prefix` and object keys), and `limit`.
  - `serialize_snapshot` includes `has_portal` on `ClientRepoSummary` and `AdminRepo` snapshot entries.
- `CTR-API-INDEX` & `apps/api-index/openapi.yaml` bumped to `1.2.0` (`38` operations).
- `CNT-WEB-CONSOLE`: `ApiIndexClient.listRepoSnapshots`, extended `createPortalTicket({ branch?, sha? })`, `validateSnapshotSha`, authenticated `/repos/:repoId/snapshots` resource route (`action()` `405`), and validated `?branch=&sha=` forwarding on `/repos/:repoId/portal`.
- `SCR-REMOTE-INDEX` (`1.2.0`): per-branch Open Portal links on non-default branch rows and an on-demand **Portal History** sheet/drawer per repository on `/` with branch filter and `Portals only` toggle.
- `CAP-SNAPSHOT-DISTRIBUTION` (`1.2.0`) & `CAP-OPERATOR-WEB-CONSOLE` (`1.2.0`) bind `INV-API-PORTAL-BRANCH-HISTORY-PINNING` and `INV-WEB-CONSOLE-PORTAL-HISTORY-AND-BRANCH-LINKS`.

## Implementation Plan
1. **Repository & API Index** (`CMP-API-INDEX-REPOSITORY`, `CMP-API-INDEX-APP`, `CTR-API-INDEX`):
   - Update `apps/api-index/src/api_index/repositories/protocol.py` and `apps/api-index/src/api_index/repositories/postgres.py` (`list_snapshots` filters + clamping).
   - Update `apps/api-index/src/api_index/api/schemas.py` (`PortalTicketRequest.branch` & `sha="latest"`).
   - Update `apps/api-index/src/api_index/api/app.py` (`has_portal` on `serialize_snapshot`, new `serialize_snapshot_history_item`).
   - Update `apps/api-index/src/api_index/api/routes_client.py` (portal ticket `branch`/`sha`/`portal_built_at`, portal root/asset `?branch=&sha=`, new `GET /v1/repos/{repo_id}/snapshots`).
   - Update `apps/api-index/openapi.yaml` (`1.2.0`) and `apps/api-index/tests/fakes.py` plus spy signatures in `test_client_api.py` and `test_admin_api.py` (test-only; covered via parent `CNT-API-INDEX`).
   - Keep `apps/api-index/src/api_index/services/portal.py` unchanged (covered via `CMP-API-INDEX-APP`; ticket pinning format preserved).
2. **Web Console** (`CNT-WEB-CONSOLE`, `SCR-REMOTE-INDEX`):
   - Update `apps/web-console/app/lib/types.ts`, `apps/web-console/app/lib/validation.ts` (`validateSnapshotSha`), and `apps/web-console/app/lib/api.server.ts` (`createPortalTicket`, `listRepoSnapshots`).
   - Update `apps/web-console/app/routes/repo-portal-open.ts` (`?branch=&sha=` validation and forwarding).
   - Add `apps/web-console/app/routes/repo-snapshots.ts` and register in `apps/web-console/app/routes.ts`.
   - Update `apps/web-console/app/routes/repos.tsx` (per-branch portal links + on-demand **Portal History** sheet).
   - Leave `apps/web-console/app/routes/portal-proxy.ts` unchanged (CSP sandbox preserved).
3. **Specs, Docs & Verification**:
   - Co-evolve `CMP-API-INDEX-REPOSITORY`, `CMP-API-INDEX-APP`, `CTR-API-INDEX`, `CNT-WEB-CONSOLE`, `SCR-REMOTE-INDEX`, `CAP-SNAPSHOT-DISTRIBUTION`, `CAP-OPERATOR-WEB-CONSOLE`.
   - Update `docs/src/reference/cli-and-api.md`, `docs/src/how-to/client-integration.md`, `docs/src/how-to/operator-console.md`, `docs/src/explanation/security.md`, `apps/api-index/docs/reference/index.md`, `apps/web-console/docs/reference/index.md`, and run `python3 docs/sync_service_docs.py`.
   - Add unit, invariant, and live PostgreSQL 18 tests in `test_portal.py`, `test_postgres_repository.py`, `test_openapi_and_probes.py`, `apps/web-console/tests/api.server.test.ts`, and `apps/web-console/tests/routes.test.tsx`.
   - Verify with pytest (+ coverage & live PG 18), ruff, ty, pnpm typecheck/test/build, `eidos delta verify`, diff review, `eidos delta apply`, and `eidos drift --base origin/main --strict --fail-on-warnings --json`.
