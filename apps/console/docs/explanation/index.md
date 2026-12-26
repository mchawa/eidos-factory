# `console` Explanation

## Thin BFF security model

The browser never talks directly to PostgreSQL 18, Temporal, Forge APIs, or `FACTORY_API_TOKEN`. Every read, mutation, and SSE stream flows through React Router server loaders/actions in `apps/console/`, which authenticate the operator's signed HTTP-only cookie before forwarding Bearer-authenticated requests to `console-api`.

## Zero LLM SDKs

`apps/console/package.json` contains zero LLM SDK dependencies, enforced continuously by `tests/test_policy_zero_llm_sdks.py`.
