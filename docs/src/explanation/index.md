# Overview, Goals & Constraints

`eidos-factory` is an open-source, self-hosted execution and orchestration plane that turns [Eidos](https://github.com/mchawa/eidos) into a high-concurrency software factory capable of driving **1,000+ parallel issues** from intake to verified, merged pull/merge requests.

Eidos already solves the hardest governance problem in agentic software engineering: living specifications (`DOM-*`, `CAP-*`, `CNT-*`, `CMP-*`, `CTR-*`, `POL-*`), declarative mutations (`DLT-*`), hypothesis spikes (`EXP-*`), AST blast-radius analysis, contract/boundary/invariant drift detection (`eidos drift`), and Git-native team memory (`MEM-*`).

What Eidos intentionally omits—under its own constitutional rule `DEC-SYS-ZERO-AI-SUBSTRATE` / `POL-ZERO-AI-CALL-DEPENDENCY` (`INV-POL-ZERO-AI-CALL-DEPENDENCY`)—is the **execution plane**: work queues, distributed scheduling, isolated sandboxes, credential brokering, human approval orchestration, and merge automation. `eidos-factory` provides that execution plane in a separate repository without ever embedding LLM SDKs or agent daemons inside `eidos-ai`.

## Primary Goals

1. **100% permissive open source (MIT / Apache-2.0)** — self-hostable end to end with zero dependency on open-core SaaS control planes. *(Note: `orjson` is licensed `MPL-2.0 AND (Apache-2.0 OR MIT)`; `psycopg` v3 is `LGPL-3.0-only`.)*
2. **Scale to 1,000+ concurrent issues** — horizontal worker fleet, conflict-aware DAG scheduling, brokered forge writes, and batched wave merging.
3. **Single-PR Spec Approval (Option 1)** — Planned Mode changes use one PR per change: Draft PR with `DLT-*` spec first → human approval in that PR → code pushed to the same PR → verify, review, and merge.
4. **Zero-trust sandbox isolation** — coding agents execute arbitrary code inside gVisor-isolated Kubernetes pods with **no Git push/merge tokens**; patches leave the sandbox as artifacts and pass deterministic checks outside the sandbox.
5. **Direct model configuration without an AI gateway** — workers receive configured model identifiers and supplied provider API keys directly, with rate-limit safety handled by orchestrator-side semaphores, backoff, and timeouts.

## Explicit Non-Goals & Constraints

| Constraint | Rationale |
| :--- | :--- |
| **No modifications to `eidos-ai` core** | Preserves `POL-ZERO-AI-CALL-DEPENDENCY`. All integration uses existing deterministic `eidos ... --json` CLI contracts (`CTR-EIDOS-CLI`) and Agent Skills. |
| **No open-core / commercial factory platforms** | Excludes OpenHands Teams/Enterprise, Warp Factories hosted runtime, and GitLab Duo Agent Platform. |
| **No AI gateway (`LiteLLM`, `Agent Router`, etc.)** | Models and provider API keys are configured directly per worker role; keeps the deployment surface smaller and simpler per project requirements (`DEC-SYS-NO-AI-GATEWAY`). |
| **No CI-native orchestration** | GitHub Actions / GitLab CI concurrent job caps (e.g., 20 concurrent standard jobs on GitHub Free; `queue: max` capped at 100 pending runs per concurrency group) and API limits cannot orchestrate 1,000+ parallel issues. CI runs strictly as final branch-protection verification. |
| **No custom LLM tool loop or MCP bridge** | Delegates coding execution to existing ACP harnesses (`Goose` and `OpenCode`) and Eidos's progressive Agent Skills (consistent with Eidos `EXP-2026-007`, which discarded an MCP bridge). Enforced by [`POL-ZERO-LLM-SDKS`](https://github.com/mchawa/eidos-factory/blob/main/eidos/policies/zero-llm-sdks.md). |
| **No mutable queue state inside Eidos YAML** | `delta.schema.yaml` and `exploration.schema.yaml` enforce `additionalProperties: false` and intentionally exclude `assignee`, `priority`, `lease`, and `retry_count`. Queue state lives in PostgreSQL, never in Git Markdown. |
| **No dark auto-merge on day 1** | Launch in light-factory mode (human merge gate) until convergence metrics clear thresholds ([Scaling & Rollout](scaling.md)). |

## Where to Go Next

- [System Architecture](architecture.md) — components, separation of responsibilities, OSS stack, and repo layout
- [Workflows & Edge Cases](workflows.md) — Option 1 single-PR lifecycle, Direct Mode, and `EXP-*` spikes
- [Security & Rate Limits](security.md) — zero-trust sandbox model and direct API key safeguards
- [Scaling & Rollout](scaling.md) — 1,000+ concurrency strategy and the 4 core readiness metrics
- [Design Decisions](decisions.md) — index of locked decisions linked to `eidos/`
