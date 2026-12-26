# `worker` Explanation

## Temporal sandbox safety via PEP 562 `__getattr__`

`worker/__init__.py` eagerly imports only `worker.workflows.*` (which depend only on `temporalio.workflow`, `temporalio.common.RetryPolicy`, and stdlib-only `factory_core.contracts.workflows`). Heavy I/O modules under `worker.activities.*` and `worker.services.*` load lazily through `__getattr__` so Temporal's `SandboxedWorkflowRunner` never imports `httpx`, `sqlalchemy`, or `subprocess` into a workflow sandbox.

## Keeping `build_retry_policy` inside `worker`

Unlike DTOs and queue naming helpers, `build_retry_policy` constructs a `temporalio.common.RetryPolicy`. Keeping it inside `worker.workflows.single_pr` preserves `factory_core.contracts` as strictly `temporalio`-free.

## Zero LLM SDKs in the control plane

The control-plane `worker` container (`apps/worker/Dockerfile`) holds zero LLM API keys and zero coding-agent harnesses. Every planner, builder, researcher, and reviewer turn runs inside an ephemeral container built from `apps/worker/Dockerfile.sandbox`.
