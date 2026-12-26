# Direct Model API Keys, Rate Limits & Security

Because `eidos-factory` intentionally omits an AI gateway (`DEC-SYS-NO-AI-GATEWAY`), each provider and MCP server stores a secret **environment variable name** only—never literal keys in [PostgreSQL configuration](../reference/configuration.md).

## Orchestrator-Side Safeguards (Replacing Gateway Controls)

1. **Per-provider concurrency semaphores** — map workers to per-provider Temporal task queues with configurable `maxConcurrentRuns` so 1,000 queued tickets do not fire 1,000 simultaneous requests into one provider quota.
2. **Jittered exponential backoff** — retry transient HTTP `429` and `5xx` responses at the activity level with bounded retries (`backoffMaxRetries`) and jitter.
3. **Hard per-attempt budgets** — enforce `maxTurnsPerStage` and wall-clock `defaultTimeoutSeconds` inside the runner so a stuck loop terminates cleanly.
4. **Wave circuit breaker** — pause dispatching new tickets if rolling failure rate (e.g., `429` / `401` / provider outage / repeated build failures) crosses a configured threshold.
5. **Provider-side spend caps** — configure hard monthly/daily spend limits directly on each model provider account as the outer financial backstop.

## Security Model (Prompt-Injection & Secret Isolation)

Learning from public August 2026 CI-agent exploits (where unprivileged issues steered write-capable coding agents toward CI secrets):

- **Authenticated control-plane intake:** `POST /v1/tickets` and `index-service` endpoints require env-referenced Bearer authentication (`FACTORY_API_TOKEN`, failing closed when unset or whitespace-only), while `/webhooks/github` verifies `X-Hub-Signature-256` and `/webhooks/gitlab` verifies `X-Gitlab-Token` (`DEC-SYS-HOSTING-COMPOSE-KUSTOMIZE`).
- **Untrusted text isolation:** external issues never trigger a write-capable build job without maintainer approval / triage gating.
- **Zero forge credentials in sandboxes:** coding agents never receive `GITHUB_TOKEN`, `GITLAB_TOKEN`, or SSH push keys. They operate on a clean repo checkout with zero forge credentials injected into sandbox env and emit `patch.diff` as an artifact.
- **Control-plane secret isolation:** `serve-worker` refuses to start if any provider `apiKeyEnv` or MCP `auth_token_env` collides with a control-plane secret environment variable. In Kubernetes (`--runner k8s`), the `worker` Deployment mounts zero LLM API keys and its `Role` has zero `secrets` read permissions; kubelet binds only the active provider key (plus `GOOGLE_API_KEY` alias for `GEMINI_API_KEY` on Goose) and any explicitly declared MCP `auth_token_env` keys via `secretKeyRef` (never `envFrom`) inside each ephemeral sandbox Pod, while `eidos_acp_runner.py` receives only `secret_env_keys` names for output redaction.
- **Kernel boundary + egress ACLs:** every Kubernetes worker sandbox runs in its own gVisor (`runsc`) pod with `runAsNonRoot: true`, `readOnlyRootFilesystem: true`, `seccompProfile: RuntimeDefault`, `capabilities.drop: ["ALL"]`, `automountServiceAccountToken: false`, and default-deny outbound network policy allowing only CoreDNS (`53`/`5353`) and external HTTPS (`443`, blocking private and cloud metadata CIDRs).
- **Accepted trade-off (no gateway):** the worker's assigned model API key *is* present inside that gVisor pod's environment. Mitigate blast radius with **dedicated, least-privilege, capped API keys per worker role** (separate keys for triage, planner, builder, and reviewer) and never mounting keys for unrelated providers or production services.
- **Independent reviewer separation:** the reviewer worker runs in a fresh pod with read-only repository state and (recommended) a different model/provider family than the builder.
- **No LLM SDKs in control plane:** enforced continuously across `pyproject.toml`, `uv.lock`, and `src/` AST imports by [`POL-ZERO-LLM-SDKS`](https://github.com/mchawa/eidos-factory/blob/main/eidos/policies/zero-llm-sdks.md) (`INV-POL-ZERO-LLM-SDKS`).
