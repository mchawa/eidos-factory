# Scaling to 1,000+ Parallel Issues & Phased Rollout

## Bottleneck Reality

At 1,000 concurrent coding agents, **LLM inference is rarely the bottleneck**—shared-repository contention, cold sandbox startup, forge API throttling, merge-queue serialization, and human review capacity dominate. (See public 1,000-agent swarm benchmarks from late 2026, where early merge rates collapsed near 11% strictly due to integration and shared-state contention.)

## Scaling Strategy by Topology

1. **Multi-repo fleet (e.g., 50–200 microservices)**
    - Partition **1 merge queue per repository**; cross-repo issues fan out with near-linear parallelism.
2. **Single large monorepo** *(primary target first per `DEC-SYS-TOPOLOGY-SINGLE-REPO`, retaining `repo_id` across all tables)*
    - Use `delta_locks` (derived from Eidos `CMP-*` / `CNT-*` / `CTR-*` / 1-hop `blast-radius`) to form a **conflict-free execution DAG**.
    - Disjoint green PRs land via **batched wave branches** (`wave_batches`): merge 10–25 verified PRs onto `factory/wave-*`, run full CI once per wave, fast-forward `main` on green, and **binary-bisect** only if a wave fails CI.
    - Move human attention upstream onto **Draft PR spec approvals, policies, and acceptance rubrics**—never reading 1,000 routine implementation diffs.

## Compute, Git & Index Optimizations

- **Pre-baked sandbox image:** layer dependencies and toolchains on top of `ghcr.io/mchawa/eidos-factory/worker:0.1` (preloading `uv==0.13.13`, `orjson==3.13.0`, `eidos-ai==1.2.0`, SHA-256 verified `goose` `v1.64.0` and `opencode` `v2.6.7`, `/opt/eidos/bin/eidos_acp_runner.py`, and vendored `.agents/skills` under `/opt/eidos/`).
- **Fast clones:** mount read-only cached Git object stores / `git clone --reference` or CoW volume snapshots so 1,000 pods do not pull 1,000 full histories over the network.
- **Warm read-only Eidos index:** the Read-Only Eidos Index Service builds `eidos/.cache/index.db` once per `(repo, main_sha)` (requiring a writable mount/`emptyDir` at `/repo` for SQLite WAL mode) and serves:
    - Fast triage/blast-radius queries for the dispatcher.
    - Pre-warmed snapshot downloads for sandboxes (each sandbox still writes to its own private copy—zero SQLite multi-writer contention).
- **Optional internal bare Git remote (deferred):** for extreme throughput against strict GitHub/GitLab API quotas, run worker branch operations against a self-hosted bare Git server and let the **Forge Broker** mirror/open PRs only for approved/ready wave results.

## Out-of-Repo Holdout Verification (Dark-Factory Gate)

Before ever enabling automatic merging for Direct Mode or low-risk waves, pair Eidos's in-repo `INV-*` tests with an **external holdout scenario suite** (and service digital twins where external APIs exist) executed *only* inside the Gatekeeper—never readable by the Builder sandbox—preventing agents from overfitting to visible tests.

## Phased Rollout Status

| Phase | Deliverable | Status | Exit Criteria |
| :--- | :--- | :--- | :--- |
| **Phase 0: Bootstrap** | `eidos init`, Python/`uv` package, Postgres DDL migrations, strict config models & contract tests. | Complete | `eidos drift` clean; schema validation and lock unit tests green. |
| **Phase 1: Single-Ticket Vertical Slice** | Local `eidos-factory run` driving Docker + `eidos` + ACP harness (`goose` / `opencode`) + Gatekeeper + artifact `patch.diff`. | Complete | 1 real Planned Mode ticket completes Draft `DLT-*` → approval → code → Gatekeeper → independent review cleanly. |
| **Phase 2: Option 1 Single-PR & Forge Broker** | GitHub & GitLab Forge Brokers, Postgres `spec_allocations` + `delta_locks`, canonical `mutations`/`expect` hash check (`eidos/spec-approved`), `EXP-*` isolated track, `eidos delta archive` workflow. | Complete | 10+ real issues merged via 1-PR flow with zero ID collisions, zero stale-approval resets, and verified tamper rejection. |
| **Phase 3: Distributed Scale & GitLab Parity** | Temporal orchestration, K8s `agent-sandbox` + gVisor `RuntimeClass`, Read-Only Eidos Index Service, GitLab REST v4 Forge Broker parity, batched wave merge queue, Docker Compose & Kustomize manifests. | Complete | Synthetic 100-ticket mixed wave (disjoint + colliding) runs cleanly with proper lock serialization and wave bisection. |
| **Phase 4: Concurrency Ramp** | Python 3.14, SQLModel + Alembic + Psycopg v3, `FactoryStageExecutor`, holdout gate, `metrics` evaluator, and ramp ladder `5 -> 25 -> 100 -> 500 -> 1,000`. | Complete (operational ramp ongoing) | Only increase concurrency when the 4 core metrics below hold steady. |

## The 4 Core Readiness Metrics

1. **Merge success rate** — target **>70–80%** of dispatched tickets reaching a clean merge (do not scale concurrency while below target).
2. **Wave CI / merge-queue latency** — time from Gatekeeper pass (`gate_passed_at`) to landing on `main` (`merged_at`).
3. **Missed conflict rate** — merge/CI conflicts occurring *despite* disjoint `delta_locks` (`missed_conflict`; measures Eidos blast-radius recall gaps).
4. **Cost per merged PR** — total tokens & compute across retries, planners, builders, and reviewers divided by *merged* PRs (plus holdout failure / `reverted` rate).

See [Evaluate Readiness & Ramp Concurrency](../how-to/ramp-concurrency.md) for the CLI command to evaluate these metrics.
