# `factory-core` Explanation

## Decoupled shared kernel

`factory-core` is the sole shared Python workspace dependency across `apps/intake`, `apps/index-service`, `apps/console-api`, and `apps/worker`. None of the four services depend on or import one another.

## Why `factory_core.contracts` has zero `temporalio` imports

Keeping workflow names, queue naming rules, and immutable DTOs in `factory_core.contracts.workflows` using only the Python standard library serves two goals:

1. Lightweight packages such as `index-service` never pull in the `temporalio` SDK transitively.
2. Temporal's `SandboxedWorkflowRunner` imports `factory_core.contracts` deterministically inside workflow sandboxes without triggering non-deterministic module side effects.

Only `cli.py` lazily imports service packages (`intake`, `console_api`, `index_service`, `worker`) inside `serve-*` commands so the unified `eidos-factory` CLI can launch any installed service without coupling the core library subpackages to `apps/*`.
