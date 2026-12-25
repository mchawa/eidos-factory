# Workflow Lifecycles & Edge Cases

`eidos-factory` implements **Option 1: Single-PR Spec Approval** (`DEC-ARCH-SINGLE-PR-HASH-GATE`), keeping `main` history clean (one PR per delivered change) while preserving human spec review inside the pull/merge request UI.

## Track A: Planned Mode (`DLT-*`) — Single PR Draft Spec → Code → Merge

Each Planned Mode ticket produces **one single PR/MR** onto `main` combining the approved `DLT-*` (marked `status: applied`), living-spec updates, implementation code, and tests.

```mermaid
sequenceDiagram
    autonumber
    participant Q as Intake / Postgres
    participant O as Orchestrator (Temporal)
    participant P as Planner Sandbox
    participant H as Human Reviewer
    participant B as Builder Sandbox
    participant G as Deterministic Gatekeeper
    participant R as Independent Reviewer
    participant F as Forge Broker / Git Host

    Q->>O: New Planned Mode ticket
    O->>Q: Allocate unique DLT-YYYY-NNNN ID
    O->>P: Context slice (read-only Eidos Index @ main_sha)
    P-->>G: Draft DLT-* patch (status: in_review, vcs.base_commit=main_sha)
    G->>G: eidos validate (schema, refs, non-empty mutations/expect)
    G->>F: Push branch factory/tkt-N, open Draft PR #123
    F-->>H: PR #123 ready for spec review (no code yet)
    H->>F: Apply `spec:approved` label (or `/approve-spec`)
    F->>O: Spec approval event (verified maintainer actor)
    O->>Q: Store canonical SHA-256 of mutations + expect; post `eidos/spec-approved`
    O->>Q: Acquire delta_locks (direct + 1-hop blast_radius); wait if colliding
    O->>B: Dispatch build (rebased branch + warm Eidos image, NO Git write creds)
    B-->>G: Emit patch.diff (code + specs + tests + status: applied)
    G->>G: Verify contract hash unchanged, protected paths clean
    G->>G: Run eidos validate, delta verify, delta audit --strict, drift --strict, tests
    G->>R: Dispatch read-only diff review (different model/harness)
    R-->>G: Review findings + pass/fail verdict
    G->>F: Push verified commits to PR #123, mark Ready for Review, post statuses
    F->>F: Merge (human gate or policy wave merge) -> 1 clean commit on main
    O->>Q: Release delta_locks; post-wave runs `eidos delta archive`
```

### Stage-by-Stage Responsibilities

| Stage | Worker / Owner | Credentials | Key Eidos Commands |
| :--- | :--- | :--- | :--- |
| **0. Intake & Triage** | Triage worker (read-only) | Model API key only | `eidos context -t "<ticket>" --tier deep --json`, `eidos index blast-radius --json` |
| **1. Plan (Spec)** | Planner worker | Model API key only | `eidos delta create <ALLOCATED_ID> --title "..." --kind <kind>` (`status: in_review`, `vcs.base_commit: <main_sha>`) |
| **Approval Gate** | Human maintainer | Forge UI / comment | Reviews Draft PR; applies `spec:approved` or posts `/approve-spec` |
| **Lock Acquisition** | Orchestrator + Postgres | DB only | Inserts `delta_locks` for `mutations[].target` + 1-hop blast radius; serializes overlapping PRs |
| **2. Build** | Builder worker | Model API key only (**no forge creds**) | `eidos context --json`, `eidos index affected-tests --uncommitted`, `eidos delta verify`, `eidos delta audit --strict`, `eidos delta apply`, `eidos drift --uncommitted --strict --fail-on-warnings --json` |
| **3. Verify** | Deterministic Gatekeeper (no LLM) | Read-only repo + artifact store | Re-checks `approved_contract_hash`, protected paths, `eidos validate`, `eidos delta verify`/`audit --strict`, `eidos drift --uncommitted --strict`, full/scoped tests |
| **4. Review** | Independent Reviewer (alt model/harness) | Read-only repo + model API key | Adversarial diff review against approved `DLT-*` + `eidos/system.md` Operating Envelope & Non-Goals, returning strict JSON `{"approved": bool, "reason": str}` |
| **5. Publish & Merge** | Forge Broker (no LLM) | Scoped GitHub App / GitLab token | Pushes verified commits to PR branch, updates `eidos/spec-approved` & `eidos/review` statuses, marks Ready for Review; PR merge/close webhook releases `delta_locks` |

## Track B: Direct Mode

For localized bugfixes, internal helpers, or doc/test polish that do not alter container/component topology, contracts, policies, or cross-domain specs:

- Skips Stage 1 (no `DLT-*`, no Draft Spec approval gate).
- Records `file_path` / owning `CMP-*` `delta_locks` in Postgres.
- Runs **Build → Gatekeeper (`eidos validate` + `eidos drift --uncommitted --strict --json` + tests) → Independent Reviewer → Forge Broker (1 PR)**.

## Track C: Exploration Track (`EXP-*`)

Under Eidos invariant `INV-SPIKE-ISOLATION`, exploration spikes execute on isolated branches and **never mutate production specifications directly**—so `EXP-*` spikes stay strictly **outside** the 1-PR code flow:

- Researcher worker runs `eidos spec create exploration <ALLOCATED_EXP_ID> --title "..."` on `factory/exp-<id>`.
- Outcome routing:
    - **`adopted`** → creates 1..N child Planned Mode tickets (`parent_ticket_id` set) referencing `graduated_from: EXP-*`, records `decision.resulting_deltas`, and archives/merges the exploration doc.
    - **`pivoted`** → spawns a follow-up Exploration ticket.
    - **`discarded`** → records findings and closes the spike (later compacted into `eidos/explorations/archive/` by `eidos delta archive`).

## Option 1 Edge Cases & Mitigations

| Edge Case | Risk | Mitigation |
| :--- | :--- | :--- |
| **Stale PR approval dismissal** | Branch protection rule *"dismiss stale approvals on new push"* wipes out the human's Stage-1 spec approval when Stage 2 pushes code commits. | Decouple spec approval (`spec:approved` label or `/approve-spec` comment by authorized maintainer) from final code merge approval. Publish a dedicated commit status `eidos/spec-approved`. |
| **Spec tampering during Stage 2** | Builder quietly alters `mutations:` or `expect:` in `DLT-*.md` to make verification pass without human consent. | Gatekeeper computes the canonical SHA-256 hash of `mutations:` + `expect:` (sorted keys, normalized whitespace; excluding `status` and `vcs` fields) and compares it against `tickets.approved_contract_hash`. Any mismatch turns `eidos/spec-approved` **red** and halts the PR for re-approval. |
| **Cross-PR conflict blindness** | Unmerged `DLT-*` files live on 1,000 open PR branches, so `eidos delta conflicts` run against `main` alone cannot see them. | When Stage 1 opens a Draft PR, the orchestrator parses `mutations[].target`, resolves 1-hop blast-radius entities from the read-only Eidos index, and writes them into `delta_locks`. Stage 2 cannot start until conflicting `held` locks clear. |
| **`DLT-YYYY-NNN` ID collisions** | In Eidos's `delta_engine.py`, `create_delta` computes `next_seq = max_seq_by_year + 1` from locally visible Git branches and appends a deterministic 4-hex SHA-256 of `base_with_slug:title`. Across 1,000 isolated sandboxes branching from the same `main`, every worker picks the same `DLT-YYYY-NNN` prefix (breaking short-prefix lookups and risking collisions on identical titles). | Orchestrator allocates a globally unique sequence number atomically from `spec_allocations` in PostgreSQL and passes it explicitly to `eidos delta create <ID>`. No change to `eidos-ai` core required. |
| **Duplicate awaiting-approval PRs** | Two tickets race to attach the same `(repo_id, pr_number)` while awaiting spec approval. | Enforced by partial unique index `uq_tickets_awaiting_approval_pr` on `tickets (repo_id, pr_number) WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL` (migration `002`). |
| **Rebase & `vcs.base_commit` drift** | Under `INV-DELTA-VERIFY-MODIFICATION-EVIDENCE`, `eidos delta verify` compares target living specs against `vcs.base_commit` / Git history. Long waits while `main` advances can stale the baseline. | Keep `vcs.base_commit` pinned to the `origin/main` SHA that Stage 2 actually builds on; if Stage 2 rebases onto a newer `main` before merging, re-run Gatekeeper and Reviewer on the rebased head SHA. |
| **Hot flat `eidos/deltas/` directory** | Hundreds of terminal deltas slow scans and clutter navigation. | Run an automated post-wave maintenance job (`DeltaArchiveWorkflow`) executing `eidos delta archive` (respecting `lifecycle.archive.keep_recent` in `eidos/eidos.yaml`) via a periodic hygiene PR. |
| **Test/policy gaming** | Builder weakens an existing `INV-*` test assertion or edits `eidos/policies/` to get green CI. | Gatekeeper checks `patch.diff` against `x-eidos.protectedPaths` (`eidos/policies/**`, `.github/workflows/**`, `.gitlab-ci.yml`, `CODEOWNERS`, and deletions/weakenings of pre-existing `INV-*` bindings not explicitly authorized in the approved `DLT-*`). |
