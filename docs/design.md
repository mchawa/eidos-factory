# eidos-factory: Architecture & Design Document

- **Status:** Draft v0.1
- **Date:** 2026-12-25
- **License:** MIT
- **Companion Repository:** [`mchawa/eidos`](https://github.com/mchawa/eidos) (`eidos-ai`, MIT)

---

## 1. Overview & Goals

`eidos-factory` is an open-source, self-hosted execution and orchestration plane that turns [Eidos](https://github.com/mchawa/eidos) into a high-concurrency software factory capable of driving **1,000+ parallel issues** from intake to verified, merged pull/merge requests.

Eidos already solves the hardest governance problem in agentic software engineering: living specifications (`DOM-*`, `CAP-*`, `CNT-*`, `CMP-*`, `CTR-*`, `POL-*`), declarative mutations (`DLT-*`), hypothesis spikes (`EXP-*`), AST blast-radius analysis, contract/boundary/invariant drift detection (`eidos drift`), and Git-native team memory (`MEM-*`).

What Eidos intentionally omits—under its own constitutional rule `DEC-SYS-ZERO-AI-SUBSTRATE` / `POL-ZERO-AI-CALL-DEPENDENCY` (`INV-POL-ZERO-AI-CALL-DEPENDENCY`)—is the **execution plane**: work queues, distributed scheduling, isolated sandboxes, credential brokering, human approval orchestration, and merge automation. `eidos-factory` provides that execution plane in a separate repository without ever embedding LLM SDKs or agent daemons inside `eidos-ai`.

### Primary Goals

1. **100% permissive open source (MIT / Apache-2.0)** — self-hostable end to end with zero dependency on open-core SaaS control planes.
2. **Scale to 1,000+ concurrent issues** — horizontal worker fleet, conflict-aware DAG scheduling, brokered forge writes, and batched wave merging.
3. **Single-PR Spec Approval (Option 1)** — Planned Mode changes use one PR per change: Draft PR with `DLT-*` spec first → human approval in that PR → code pushed to the same PR → verify, review, and merge.
4. **Zero-trust sandbox isolation** — coding agents execute arbitrary code inside gVisor-isolated Kubernetes pods with **no Git push/merge tokens**; patches leave the sandbox as artifacts and pass deterministic checks outside the sandbox.
5. **Direct model configuration without an AI gateway** — workers receive configured model identifiers and supplied provider API keys directly, with rate-limit safety handled by orchestrator-side semaphores, backoff, and timeouts.

---

## 2. Explicit Non-Goals & Constraints

| Constraint | Rationale |
| :--- | :--- |
| **No modifications to `eidos-ai` core** | Preserves `POL-ZERO-AI-CALL-DEPENDENCY`. All integration uses existing deterministic `eidos ... --json` CLI contracts (`CTR-EIDOS-CLI`) and Agent Skills. |
| **No open-core / commercial factory platforms** | Excludes OpenHands Teams/Enterprise, Warp Factories hosted runtime, and GitLab Duo Agent Platform. |
| **No AI gateway (`LiteLLM`, `Agent Router`, etc.)** | Models and provider API keys are configured directly per worker role; keeps the deployment surface smaller and simpler per project requirements. |
| **No CI-native orchestration** | GitHub Actions / GitLab CI concurrent job caps (e.g., 20 concurrent standard jobs on GitHub Free; `queue: max` capped at 100 pending runs per concurrency group) and API limits cannot orchestrate 1,000+ parallel issues. CI runs strictly as final branch-protection verification. |
| **No custom LLM tool loop or MCP bridge** | Delegates coding execution to existing ACP / headless CLI harnesses and Eidos's progressive Agent Skills (consistent with Eidos `EXP-2026-007`, which discarded an MCP bridge). |
| **No mutable queue state inside Eidos YAML** | `delta.schema.yaml` and `exploration.schema.yaml` enforce `additionalProperties: false` and intentionally exclude `assignee`, `priority`, `lease`, and `retry_count`. Queue state lives in PostgreSQL, never in Git Markdown. |
| **No dark auto-merge on day 1** | Launch in light-factory mode (human merge gate) until convergence metrics clear thresholds (Section 12). |

---

## 3. System Architecture

```mermaid
flowchart TD
    Issues["GitHub / GitLab Issues (Optional Intake)"] --> Intake["Intake Adapter"]
    API["CLI / Webhook / Batch Intake"] --> Intake
    Intake --> Queue[("PostgreSQL: tickets, spec_allocations, delta_locks, worker_runs")]

    subgraph ControlPlane["Control Plane (MIT / Apache-2.0)"]
        Orch["Durable Orchestrator (Temporal / Hatchet)"]
        IdxSvc["Read-Only Eidos Index Service (per repo @ main_sha)"]
        Gate["Deterministic Gatekeeper (Outside Sandbox)"]
        Broker["Forge Broker (Scoped App / Token Write Queue)"]
    end

    Queue <--> Orch
    Orch <--> IdxSvc
    Orch -->|"Dispatch w/ per-provider semaphore"| Sandboxes

    subgraph Sandboxes["Isolated Worker Fleet (K8s agent-sandbox + gVisor)"]
        Planner["Planner Worker (ACP / CLI)"]
        Builder["Builder Worker (ACP / CLI)"]
        Researcher["Researcher Worker (EXP-* Spike)"]
        Reviewer["Independent Reviewer (Read-Only, Alt Model)"]
    end

    Sandboxes -->|"Direct API keys (env)"| Providers["Model Provider APIs"]
    Planner -->|"Draft DLT-* patch"| Gate
    Builder -->|"Code + Spec + Test patch.diff"| Gate
    Researcher -->|"Isolated EXP-* branch patch"| Gate
    Gate -->|"Verified patch & status"| Reviewer
    Reviewer -->|"Exact-head review & status"| Broker
    Gate -->|"Verified branch ops"| Broker

    Broker -->|"Single PR / Wave Batch Merge"| GitHost["GitHub / GitLab / Internal Bare Git"]
    GitHost -.->|"Post-wave trigger"| Archive["eidos delta archive Job"]
```

### Separation of Responsibilities

- **Eidos (`eidos-ai`)** owns specification schemas, AST graph indexing, context slicing, conflict verification, drift/contract/invariant checking, and team memory (`MEM-*`). Every sandbox operates on its own local `eidos/.cache/index.db`, avoiding SQLite multi-writer contention.
- **PostgreSQL** owns high-churn operational state: ticket routing, leases, retries, unique `DLT-*` / `EXP-*` ID allocation, open-PR blast-radius locks, approval contract hashes, and audit logs.
- **Durable Orchestrator** owns workflow lifecycle, retries, human-approval signals, per-provider concurrency semaphores, and wave scheduling.
- **Gatekeeper** owns deterministic verification *outside* the agent's writable sandbox so a compromised or hallucinating worker cannot weaken checks or bypass contract approvals.
- **Forge Broker** is the *only* component holding Git push, PR/MR, label, and status write credentials.

---

## 4. Open-Source Technology Stack

| Layer | Choice | License | Role & Notes |
| :--- | :--- | :--- | :--- |
| **Orchestrator** | `temporalio/temporal` *(recommended)* or `hatchet-dev/hatchet` | MIT | **Temporal** handles massive concurrent workflows, parent/child wave orchestration, human-approval signals, sharded task queues, and replay auditability. **Hatchet** (Postgres-backed, load-tested to 10k tasks/sec) is a lighter-ops alternative with dynamic concurrency keys and fair queueing. |
| **State & Lock Store** | PostgreSQL | Open source | Operational queue, atomic `DLT-*`/`EXP-*` sequences, cross-PR `delta_locks`, contract hash ledger, run receipts. |
| **Sandbox Orchestration** | Kubernetes + `kubernetes-sigs/agent-sandbox` | Apache-2.0 | SIG Apps CRD/controller for stateful, singleton agent pods with pause/resume, stable identity, and `RuntimeClass` isolation. |
| **Kernel Isolation** | gVisor (`runsc`) *(upgrade path: Kata Containers / Firecracker)* | Open source | Userspace kernel boundary per worker pod so arbitrary builds, installs, or prompt-injected shell commands cannot exploit a shared host kernel. |
| **Factory Config Format** | `warpdotdev/open-factory-spec` v0.1 + `x-eidos:` extension | MIT | Repository-native `factory.yaml` + `workers/<role>/worker.md` + `runners/*.yaml`, avoiding a bespoke YAML format. |
| **Agent Harness** | Agent Client Protocol (`ACP`) & headless CLI subprocesses (`goose acp`, `opencode`, Codex CLI, Gemini CLI, optional BYO CLIs) | Apache-2.0 / MIT | Clean `prompt + context -> patch.diff + exit_code + logs` seam; orchestrator carries zero LLM SDK dependencies. |
| **Governance Substrate** | `eidos-ai` (`ghcr.io/mchawa/eidos/eidos:1` + 5 Agent Skills) | MIT | Context slicing, SpecDeltas, AST blast radius, contract parity, invariant bindings, drift detection, and team memory. |
| **Control-Plane Implementation** | Python 3.14+, `uv`, Typer, Pydantic, SQLModel, `psycopg` v3, Alembic, `orjson`, `fastyaml-rs` | MIT / Apache-2.0 (`orjson`: MPL-2.0 AND Apache-2.0/MIT; `psycopg`: LGPL-3.0-only) | Aligns with `mchawa/eidos` tooling, SQLAlchemy 2.1's default Postgres driver, Rust-backed JSON/YAML parsing, and versioned async migrations. |
| **Forge Broker** | Custom thin service (this repo) | MIT | Centralizes GitHub App / GitLab API writes, push serialization, rate-limit backoff, and status aggregation. Optional internal bare Git remote for zero external API contention. |

---

## 5. Data Model: Separating Work Queue from Eidos Specs

### Why Tickets Are Not `SpecDelta`s or `Exploration`s

| Concept | Owner | Mutability | Cardinality |
| :--- | :--- | :--- | :--- |
| **Ticket** | PostgreSQL *(optionally mirrored from GitHub/GitLab Issues)* | High-churn (leases, retries, queue state, PR URL, actor approvals) | 1 per requested unit of work |
| **Exploration (`EXP-*`)** | Git (`eidos/explorations/`) | Branch-isolated spike (`INV-SPIKE-ISOLATION`); outcome `adopted` / `discarded` / `pivoted` | 0..N per ticket; `adopted` can fan out to multiple `DLT-*` tickets |
| **SpecDelta (`DLT-*`)** | Git (`eidos/deltas/`) | Commit-backed mutation contract (`intent`, `mutations`, `expect`, `tombstone`, `decisions`, `vcs`) | 1 per Planned Mode PR (0 for Direct Mode) |

External issue links (`external_forge`, `external_issue_id`, `pr_number`) live in PostgreSQL rather than inside `DLT-*` frontmatter so `eidos-ai` v1 schemas stay untouched.

### PostgreSQL Schema (Draft)

```sql
CREATE TABLE repos (
    id                  BIGSERIAL PRIMARY KEY,
    slug                TEXT NOT NULL UNIQUE,          -- e.g. 'mchawa/eidos'
    forge               TEXT NOT NULL CHECK (forge IN ('github', 'gitlab', 'bare_git')),
    default_branch      TEXT NOT NULL DEFAULT 'main',
    internal_remote_url TEXT,                          -- optional bare Git remote for internal waves
    indexed_main_sha    TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Atomic sequence allocator preventing DLT-YYYY-NNN collisions across parallel sandboxes
CREATE TABLE spec_allocations (
    repo_id    BIGINT NOT NULL REFERENCES repos(id),
    prefix     TEXT NOT NULL CHECK (prefix IN ('DLT', 'EXP')),
    year       INT NOT NULL,
    last_seq   INT NOT NULL DEFAULT 0,
    PRIMARY KEY (repo_id, prefix, year)
);

CREATE TABLE tickets (
    id                      BIGSERIAL PRIMARY KEY,
    repo_id                 BIGINT NOT NULL REFERENCES repos(id),
    parent_ticket_id        BIGINT REFERENCES tickets(id), -- set when EXP-* spawns DLT-* tickets
    external_forge          TEXT,
    external_issue_id       TEXT,
    title                   TEXT NOT NULL,
    body                    TEXT NOT NULL,
    mode                    TEXT NOT NULL CHECK (mode IN ('direct', 'planned', 'exploration')),
    state                   TEXT NOT NULL CHECK (state IN (
                                'queued', 'triaging', 'planning', 'awaiting_spec_approval',
                                'waiting_lock', 'building', 'verifying', 'reviewing',
                                'awaiting_merge', 'merging', 'merged', 'blocked', 'failed', 'cancelled'
                            )),
    branch_name             TEXT,                      -- e.g. 'factory/tkt-1042'
    pr_number               INT,
    exp_id                  TEXT,                      -- e.g. 'EXP-2026-0042'
    dlt_id                  TEXT,                      -- e.g. 'DLT-2026-1042'
    base_commit_sha         TEXT,                      -- origin/main SHA at delta creation
    approved_contract_hash  TEXT,                      -- SHA-256 of canonical mutations + expect
    approved_by             TEXT,
    approved_at             TIMESTAMPTZ,
    priority                INT NOT NULL DEFAULT 100,
    attempts                INT NOT NULL DEFAULT 0,
    max_attempts            INT NOT NULL DEFAULT 3,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (repo_id, external_forge, external_issue_id)
);

-- Cross-PR conflict ledger covering ALL open unmerged DLT-* PRs and Direct Mode path scopes
CREATE TABLE delta_locks (
    repo_id      BIGINT NOT NULL REFERENCES repos(id),
    ticket_id    BIGINT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    scope_kind   TEXT NOT NULL CHECK (scope_kind IN ('entity_direct', 'entity_blast_radius', 'file_path')),
    scope_key    TEXT NOT NULL,                        -- e.g. 'CMP-DELTA-ENGINE', 'CTR-EIDOS-CLI', 'src/foo.py'
    operation    TEXT NOT NULL CHECK (operation IN ('add', 'modify', 'remove', 'deprecate', 'read_guard')),
    lock_state   TEXT NOT NULL CHECK (lock_state IN ('declared', 'held', 'released')),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (repo_id, ticket_id, scope_kind, scope_key)
);

CREATE INDEX idx_delta_locks_active
    ON delta_locks (repo_id, scope_key, lock_state)
    WHERE lock_state IN ('declared', 'held');

CREATE TABLE worker_runs (
    id              BIGSERIAL PRIMARY KEY,
    ticket_id       BIGINT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    stage           TEXT NOT NULL CHECK (stage IN ('triage', 'explore', 'plan', 'build', 'verify', 'review')),
    provider        TEXT NOT NULL,
    model           TEXT NOT NULL,
    harness         TEXT NOT NULL,                     -- e.g. 'goose', 'opencode', 'codex', 'gemini'
    sandbox_name    TEXT,
    exit_code       INT,
    input_tokens    BIGINT,
    output_tokens   BIGINT,
    patch_sha256    TEXT,
    artifact_uri    TEXT,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);

CREATE TABLE wave_batches (
    id            BIGSERIAL PRIMARY KEY,
    repo_id       BIGINT NOT NULL REFERENCES repos(id),
    wave_branch   TEXT NOT NULL,                       -- e.g. 'factory/wave-20261225-001'
    state         TEXT NOT NULL CHECK (state IN ('assembling', 'testing', 'bisecting', 'merged', 'aborted')),
    ticket_ids    BIGINT[] NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    merged_at     TIMESTAMPTZ
);

CREATE TABLE audit_events (
    id          BIGSERIAL PRIMARY KEY,
    ticket_id   BIGINT REFERENCES tickets(id) ON DELETE SET NULL,
    actor       TEXT NOT NULL,
    event_type  TEXT NOT NULL,
    payload     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

---

## 6. Workflow Lifecycles (Option 1: Single-PR Flow)

### Track A: Planned Mode (`DLT-*`) — Single PR Draft Spec → Code → Merge

Each Planned Mode ticket produces **one single PR** onto `main` combining the approved `DLT-*` (marked `status: applied`), living-spec updates, implementation code, and tests.

```mermaid
sequenceDiagram
    autonumber
    participant Q as Intake / Postgres
    participant O as Orchestrator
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

#### Stage-by-Stage Responsibilities

| Stage | Worker / Owner | Credentials | Key Eidos Commands |
| :--- | :--- | :--- | :--- |
| **0. Intake & Triage** | Triage worker (read-only) | Model API key only | `eidos context -t "<ticket>" --tier deep --json`, `eidos index blast-radius --json` |
| **1. Plan (Spec)** | Planner worker | Model API key only | `eidos delta create <ALLOCATED_ID> --title "..." --kind <kind>` (`status: in_review`, `vcs.base_commit: <main_sha>`) |
| **Approval Gate** | Human maintainer | Forge UI / comment | Reviews Draft PR; applies `spec:approved` or posts `/approve-spec` |
| **Lock Acquisition** | Orchestrator + Postgres | DB only | Inserts `delta_locks` for `mutations[].target` + 1-hop blast radius; serializes overlapping PRs |
| **2. Build** | Builder worker | Model API key only (**no forge creds**) | `eidos context --json`, `eidos index affected-tests --uncommitted`, `eidos delta verify`, `eidos delta audit --strict`, `eidos drift --base origin/main --strict --fail-on-warnings --json`, `eidos delta apply` |
| **3. Verify** | Deterministic Gatekeeper (no LLM) | Read-only repo + artifact store | Re-checks `approved_contract_hash`, protected paths, `eidos validate`, `eidos delta verify`/`audit --strict`, `eidos drift --strict`, full/scoped tests |
| **4. Review** | Independent Reviewer (alt model/harness) | Read-only repo + model API key | Adversarial diff review against approved `DLT-*` + `eidos/system.md` Operating Envelope & Non-Goals |
| **5. Publish & Merge** | Forge Broker (no LLM) | Scoped GitHub App / GitLab token | Pushes verified commits to PR branch, updates `eidos/spec-approved` & `eidos/review` statuses, marks Ready for Review, queues single/wave merge |

### Track B: Direct Mode

For localized bugfixes, internal helpers, or doc/test polish that do not alter container/component topology, contracts, policies, or cross-domain specs:

- Skips Stage 1 (no `DLT-*`, no Draft Spec approval gate).
- Records `file_path` / owning `CMP-*` `delta_locks` in Postgres.
- Runs **Build → Gatekeeper (`eidos validate` + `eidos drift --base origin/main --strict --json` + tests) → Independent Reviewer → Forge Broker (1 PR)**.

### Track C: Exploration Track (`EXP-*`)

Under Eidos invariant `INV-SPIKE-ISOLATION`, exploration spikes execute on isolated branches and **never mutate production specifications directly**—so `EXP-*` spikes stay strictly **outside** the 1-PR code flow:

- Researcher worker runs `eidos spec create exploration <ALLOCATED_EXP_ID> --title "..."` on `factory/exp-<id>`.
- Outcome routing:
  - **`adopted`** → creates 1..N child Planned Mode tickets (`parent_ticket_id` set) referencing `graduated_from: EXP-*`, records `decision.resulting_deltas`, and archives/merges the exploration doc.
  - **`pivoted`** → spawns a follow-up Exploration ticket.
  - **`discarded`** → records findings and closes the spike (later compacted into `eidos/explorations/archive/` by `eidos delta archive`).

---

## 7. Option 1 Edge Cases & Mitigations

| Edge Case | Risk | Mitigation |
| :--- | :--- | :--- |
| **Stale PR approval dismissal** | Branch protection rule *"dismiss stale approvals on new push"* wipes out the human's Stage-1 spec approval when Stage 2 pushes code commits. | Decouple spec approval (`spec:approved` label or `/approve-spec` comment by authorized maintainer) from final code merge approval. Publish a dedicated commit status `eidos/spec-approved`. |
| **Spec tampering during Stage 2** | Builder quietly alters `mutations:` or `expect:` in `DLT-*.md` to make verification pass without human consent. | Gatekeeper computes the canonical SHA-256 hash of `mutations:` + `expect:` (sorted keys, normalized whitespace; excluding `status` and `vcs` fields) and compares it against `tickets.approved_contract_hash`. Any mismatch turns `eidos/spec-approved` **red** and halts the PR for re-approval. |
| **Cross-PR conflict blindness** | Unmerged `DLT-*` files live on 1,000 open PR branches, so `eidos delta conflicts` run against `main` alone cannot see them. | When Stage 1 opens a Draft PR, the orchestrator parses `mutations[].target`, resolves 1-hop blast-radius entities from the read-only Eidos index, and writes them into `delta_locks`. Stage 2 cannot start until conflicting `held` locks clear. |
| **`DLT-YYYY-NNN` ID collisions** | In Eidos's `delta_engine.py`, `create_delta` computes `next_seq = max_seq_by_year + 1` from locally visible Git branches and appends a deterministic 4-hex SHA-256 of `base_with_slug:title`. Across 1,000 isolated sandboxes branching from the same `main`, every worker picks the same `DLT-YYYY-NNN` prefix (breaking short-prefix lookups and risking collisions on identical titles). | Orchestrator allocates a globally unique sequence number atomically from `spec_allocations` in PostgreSQL and passes it explicitly to `eidos delta create <ID>`. No change to `eidos-ai` core required. |
| **Rebase & `vcs.base_commit` drift** | Under `INV-DELTA-VERIFY-MODIFICATION-EVIDENCE`, `eidos delta verify` compares target living specs against `vcs.base_commit` / Git history. Long waits while `main` advances can stale the baseline. | Keep `vcs.base_commit` pinned to the `origin/main` SHA that Stage 2 actually builds on; if Stage 2 rebases onto a newer `main` before merging, re-run `Gatekeeper` and `Reviewer` on the rebased head SHA. |
| **Hot flat `eidos/deltas/` directory** | Hundreds of terminal deltas slow scans and clutter navigation. | Run an automated post-wave maintenance job executing `eidos delta archive` (respecting `lifecycle.archive.keep_recent` in `eidos/eidos.yaml`) via a periodic hygiene PR. |
| **Test/policy gaming** | Builder weakens an existing `INV-*` test assertion or edits `eidos/policies/` to get green CI. | Gatekeeper checks `patch.diff` against `x-eidos.protected_paths` (`eidos/policies/**`, `.github/workflows/**`, `.gitlab-ci.yml`, `CODEOWNERS`, and deletions/weakenings of pre-existing `INV-*` bindings not explicitly authorized in the approved `DLT-*`). |

---

## 8. Direct Model API Keys, Rate-Limit Control & Security (No AI Gateway)

Because `eidos-factory` intentionally omits an AI gateway, each worker role specifies its `provider`, `model`, and secret **environment variable name** (never literal keys in `factory.yaml`).

### Orchestrator-Side Safeguards (Replacing Gateway Controls)

1. **Per-provider concurrency semaphores** — map workers to per-provider Temporal task queues (or semaphore buckets) with configurable `max_concurrent_runs` so 1,000 queued tickets do not fire 1,000 simultaneous requests into one provider quota.
2. **Jittered exponential backoff** — retry transient HTTP `429` and `5xx` responses at the activity level with bounded retries and jitter.
3. **Hard per-attempt budgets** — enforce `max_turns` and wall-clock `timeout_seconds` per stage inside the runner so a stuck loop terminates cleanly.
4. **Wave circuit breaker** — pause dispatching new tickets if rolling failure rate (e.g., `429` / `401` / provider outage / repeated build failures) crosses a configured threshold.
5. **Provider-side spend caps** — configure hard monthly/daily spend limits directly on each model provider account as the outer financial backstop.

### Security Model (Prompt-Injection & Secret Isolation)

Learning from public August 2026 CI-agent exploits (where unprivileged issues steered write-capable coding agents toward CI secrets):

- **Untrusted text isolation:** external issues never trigger a write-capable build job without maintainer approval / triage gating.
- **Zero forge credentials in sandboxes:** coding agents never receive `GITHUB_TOKEN`, `GITLAB_TOKEN`, or SSH push keys. They operate on a clean repo checkout and emit `patch.diff` as an artifact.
- **Kernel boundary + egress ACLs:** every sandbox runs in its own gVisor (`runsc`) pod with default-deny outbound network policy allowing only the configured model provider API host(s) (and read-only internal package mirrors if enabled).
- **Accepted trade-off (no gateway):** the worker's assigned model API key *is* present inside that gVisor pod's environment. Mitigate blast radius with **dedicated, least-privilege, capped API keys per worker role** (separate keys for triage, planner, builder, and reviewer) and never mounting keys for unrelated providers or production services.
- **Independent reviewer separation:** the reviewer worker runs in a fresh pod with read-only repository state and (recommended) a different model/provider family than the builder.

---

## 9. Scaling to 1,000+ Parallel Issues

### Bottleneck Reality

At 1,000 concurrent coding agents, **LLM inference is rarely the bottleneck**—shared-repository contention, cold sandbox startup, forge API throttling, merge-queue serialization, and human review capacity dominate. (See public 1,000-agent swarm benchmarks from late 2026, where early merge rates collapsed near 11% strictly due to integration and shared-state contention.)

### Scaling Strategy by Topology

1. **Multi-repo fleet (e.g., 50–200 microservices)**
   - Partition **1 merge queue per repository**; cross-repo issues fan out with near-linear parallelism.
2. **Single large monorepo**
   - Use `delta_locks` (derived from Eidos `CMP-*` / `CNT-*` / `CTR-*` / 1-hop `blast-radius`) to form a **conflict-free execution DAG**.
   - Disjoint green PRs land via **batched wave branches** (`wave_batches`): merge 10–25 verified PRs onto `factory/wave-*`, run full CI once per wave, fast-forward `main` on green, and **binary-bisect** only if a wave fails CI.
   - Move human attention upstream onto **Draft PR spec approvals, policies, and acceptance rubrics**—never reading 1,000 routine implementation diffs.

### Compute, Git & Index Optimizations

- **Pre-baked sandbox image:** layer dependencies and toolchains on top of `ghcr.io/mchawa/eidos/eidos:1` plus the 5 Eidos Agent Skills (`npx skills add mchawa/eidos --all`).
- **Fast clones:** mount read-only cached Git object stores / `git clone --reference` or CoW volume snapshots so 1,000 pods do not pull 1,000 full histories over the network.
- **Warm read-only Eidos index:** the Read-Only Eidos Index Service builds `eidos/.cache/index.db` once per `(repo, main_sha)` and serves:
  - Fast triage/blast-radius queries for the dispatcher.
  - Pre-warmed snapshot downloads for sandboxes (each sandbox still writes to its own private copy—zero SQLite multi-writer contention).
- **Optional internal bare Git remote:** for extreme throughput against strict GitHub/GitLab API quotas, run all 1,000 worker branch operations against a self-hosted bare Git server and let the **Forge Broker** mirror/open PRs only for approved/ready wave results.

### Out-of-Repo Holdout Verification (Future Dark-Factory Tier)

Before ever enabling automatic merging for Direct Mode or low-risk waves, pair Eidos's in-repo `INV-*` tests with an **external holdout scenario suite** (and service digital twins where external APIs exist) executed *only* inside the Gatekeeper—never readable by the Builder sandbox—preventing agents from overfitting to visible tests.

---

## 10. Configuration Format (`factory.yaml`)

Follows `warpdotdev/open-factory-spec` v0.1 (`MIT`) with Eidos- and factory-specific settings isolated cleanly under the standard `x-eidos` extension key:

```yaml
schemaVersion: "0.1"
name: my-eidos-factory

repositories:
  - owner: mchawa
    name: eidos

workerDefaults:
  harness: goose             # goose | opencode | codex | gemini
  runner: k8s-gvisor-small

secrets:
  - ANTHROPIC_API_KEY
  - OPENAI_API_KEY
  - GEMINI_API_KEY

networkPolicy:
  allowEgressHosts:
    - api.anthropic.com
    - api.openai.com
    - generativelanguage.googleapis.com

x-eidos:
  baseRef: origin/main
  strictDrift: true
  failOnWarnings: true
  specApproval:
    label: spec:approved
    command: /approve-spec
    statusContext: eidos/spec-approved
    hashSections:
      - mutations
      - expect
  protectedPaths:
    - "eidos/policies/**"
    - ".github/workflows/**"
    - ".gitlab-ci.yml"
    - "CODEOWNERS"
  mergePolicy:
    mode: human              # human | direct_mode_auto | wave_auto (enable only after calibration)
    waveBatchSize: 15
    requireIndependentReview: true
  providers:
    anthropic:
      apiKeyEnv: ANTHROPIC_API_KEY
      maxConcurrentRuns: 40
      backoffMaxRetries: 5
    openai:
      apiKeyEnv: OPENAI_API_KEY
      maxConcurrentRuns: 60
      backoffMaxRetries: 5
    google:
      apiKeyEnv: GEMINI_API_KEY
      maxConcurrentRuns: 60
      backoffMaxRetries: 5
  runners:
    defaultTimeoutSeconds: 1800
    maxTurnsPerStage: 40
    prebakedImage: ghcr.io/mchawa/eidos/eidos:1
```

Worker role definitions live alongside `factory.yaml` in `workers/{triage,planner,builder,researcher,reviewer}/worker.md`, and runner specs in `runners/k8s-gvisor-small.yaml`.

---

## 11. Proposed Repository Structure

```text
eidos-factory/
├── docs/
│   └── design.md                  # This document
├── eidos/                         # Initialized via `eidos init` in Phase 0 (dogfooding Eidos)
├── src/
│   └── eidos_factory/
│       ├── cli.py                 # Typer CLI (run, serve, broker, status, unlock, archive)
│       ├── config/                # Open Factory Spec v0.1 + x-eidos Pydantic loader
│       ├── db/                    # PostgreSQL migrations, ticket/allocation/lock repos
│       ├── intake/                # GitHub/GitLab issue sync & webhook/CLI intake
│       ├── index_service/         # Read-only Eidos index cache keyed by (repo, main_sha)
│       ├── scheduler/             # DAG conflict matcher, blast-radius locks, wave batcher
│       ├── workflows/             # Temporal (or Hatchet) workflow & activity definitions
│       ├── runner/                # Local Docker (Phase 1) & K8s agent-sandbox + gVisor runner
│       ├── adapters/              # Headless ACP / CLI harness adapters (goose, opencode, codex, gemini)
│       ├── gatekeeper/            # Hash check, protected paths, eidos validate/drift/delta/tests
│       └── forge_broker/          # Scoped GitHub App / GitLab / bare-Git push & PR broker
├── workers/                       # Role prompts (triage, planner, builder, researcher, reviewer)
├── runners/                       # OFS runner specs
├── docker/                        # Worker image layered on ghcr.io/mchawa/eidos/eidos:1
├── deploy/
│   └── k8s/                       # Temporal/Postgres/agent-sandbox/gVisor manifests & NetworkPolicies
└── tests/                         # Unit, contract, lock-contention, and E2E integration tests
```

---

## 12. Phased Rollout & Readiness Metrics

| Phase | Deliverable | Exit Criteria |
| :--- | :--- | :--- |
| **Phase 0: Bootstrap** | Run `eidos init`, scaffold Python/`uv` package, Postgres DDL migrations, `factory.yaml` (`x-eidos`) parser & contract tests. | `eidos drift` clean; schema validation and lock unit tests green. |
| **Phase 1: Single-Ticket Vertical Slice** | Local `eidos-factory run --ticket <id>` driving Docker + `eidos` + 1 ACP/CLI harness + Gatekeeper + artifact `patch.diff` (no daemon, no auto-merge). | 1 real Planned Mode ticket completes Draft `DLT-*` → approval → code → Gatekeeper → independent review cleanly. |
| **Phase 2: Option 1 Single-PR & Forge Broker** | GitHub App Forge Broker, Postgres `spec_allocations` + `delta_locks`, canonical `mutations`/`expect` hash check (`eidos/spec-approved`), `EXP-*` isolated track, `eidos delta archive` job. | 10+ real issues merged via 1-PR flow with zero ID collisions, zero stale-approval resets, and verified tamper rejection. |
| **Phase 3: Distributed Scale & GitLab Parity** | Temporal (or Hatchet) orchestration, K8s `agent-sandbox` + gVisor `RuntimeClass`, Read-Only Eidos Index Service, GitLab CE/API Forge Broker adapter, batched wave merge queue. | Synthetic 100-ticket mixed wave (disjoint + colliding) runs cleanly with proper lock serialization and wave bisection. |
| **Phase 4: Concurrency Ramp** | Scale concurrency `5 -> 25 -> 100 -> 500 -> 1,000` (optionally introducing internal bare Git remote + out-of-repo holdout evals). | Only increase concurrency when the 4 core metrics below hold steady. |

### The 4 Core Readiness Metrics

1. **Merge success rate** — target **>70–80%** of dispatched tickets reaching a clean merge (do not scale concurrency while below target).
2. **Wave CI / merge-queue latency** — time from Gatekeeper pass to landing on `main`.
3. **Missed conflict rate** — merge/CI conflicts occurring *despite* disjoint `delta_locks` (measures Eidos blast-radius recall gaps).
4. **Cost per merged PR** — total tokens & compute across retries, planners, builders, and reviewers divided by *merged* PRs (plus holdout failure / revert rate).

---

## 13. Locked Architectural Decisions

1. **Orchestrator:** `temporalio/temporal` (MIT) — durable workflows, Option 1 PR approval signals, per-provider task queues for rate-limit semaphores, and periodic `DeltaArchiveWorkflow`.
2. **Primary repo topology:** Single-repo first (keeping `repo_id` across PostgreSQL tables and store contracts so multi-repo expansion remains non-breaking).
3. **Forge Brokers & default worker harness:** Both **GitHub** (REST v3 Git Data API + GraphQL ready toggle + `X-Hub-Signature-256`) and **GitLab** (REST v4 + `X-Gitlab-Token`) behind a shared `ForgeBroker` protocol (internal bare Git deferred). Default harness: `goose` (`aaif-goose/goose`, Apache-2.0).
