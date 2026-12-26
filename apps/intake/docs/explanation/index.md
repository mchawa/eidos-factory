# `intake` Explanation

## Zero dependency on `worker`

`intake` never imports `worker`. Instead, `TemporalTicketDispatcher` imports wire-compatible DTOs and registered string constants (`SINGLE_PR_WORKFLOW_NAME`, `APPROVE_SPEC_SIGNAL_NAME`) from `factory_core.contracts.workflows` and invokes Temporal via `start_workflow(SINGLE_PR_WORKFLOW_NAME, ...)` and `handle.signal(APPROVE_SPEC_SIGNAL_NAME, ...)`.

## Security boundaries

- **No forge write tokens**: `intake` only verifies inbound webhooks and reads/writes ticket state in PostgreSQL 18; it never mounts `GITHUB_TOKEN` or `GITLAB_TOKEN`.
- **Shared circuit breaker**: `TemporalTicketDispatcher.submit_ticket` checks `FactoryStateStore.is_dispatch_allowed()` before starting workflows, returning HTTP `503` when tripped while allowing approval and PR-close webhooks to keep draining.
- **Bounded request bodies**: ticket and webhook bodies are streamed with hard byte limits (`413` on overflow) before JSON parsing with `orjson`.
