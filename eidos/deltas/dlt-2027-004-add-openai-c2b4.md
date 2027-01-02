---
type: delta/mutation
id: DLT-2027-004-ADD-OPENAI-C2B4
title: Add OpenAI-compatible embedding backend to svc-embed
status: applied
vcs:
  branch: main
  base_commit: a53bd100c82d30710ab629018b9b20b72776631a
intent:
  kind: feature
  motivation: "Allow operators to configure svc-embed with any OpenAI-compatible /v1/embeddings HTTP provider (OpenAI, Azure OpenAI, Gemini OpenAI-compat, Ollama, vLLM, Hugging Face TEI) via EMBED_BACKEND=openai_compat alongside the default local Harrier ONNX pool, implemented strictly over httpx + orjson + stdlib with zero LLM SDKs (POL-ZERO-LLM-SDKS) and zero changes to api-index or worker-indexer contracts."
mutations:
  - operation: modify
    target: POL-ZERO-LLM-SDKS
    details: "Clarify that optional EMBED_BACKEND=openai_compat runs strictly over httpx + orjson + stdlib with zero LLM SDK packages anywhere."
    expect:
      body:
        contains:
          - "EMBED_BACKEND=openai_compat"
          - "openai_compat.py"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Update System vision, operating envelope, and technical profile to reflect dual Harrier ONNX (default) and optional OpenAI-compatible HTTP backends in svc-embed."
    expect:
      body:
        contains:
          - "EMBED_BACKEND=openai_compat"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Add optional OpenAI-Compatible Embedding Endpoint to c4_context.external_systems and C4Context diagram."
    expect:
      body:
        contains:
          - "OpenAI-Compatible Provider"
          - "EMBED_BACKEND=openai_compat"
  - operation: modify
    target: DOM-REMOTE-INDEXING
    details: "Update bounded-context narrative for svc-embed supporting both local Harrier ONNX and optional OpenAI-compatible HTTP upstream."
    expect:
      body:
        contains:
          - "OpenAI-compatible HTTP upstream"
  - operation: modify
    target: PER-DEVELOPER-CLIENT
    details: "Make developer persona embedding prose backend-agnostic across Harrier ONNX and OpenAI-compatible backends."
    expect:
      body:
        contains:
          - "POST /v1/embed"
        not_contains:
          - "Harrier ONNX"
  - operation: modify
    target: CNT-SVC-EMBED
    details: "Add DEC-SVC-EMBED-OPENAI-COMPAT-BACKEND, update runtime and Architectural Boundary for EMBED_BACKEND=harrier|openai_compat, and sync Public Surface exports."
    expect:
      frontmatter:
        runtime: "Python 3.14 / FastAPI / Pydantic v2 / Uvicorn / httpx / ONNX Runtime"
        decisions.id:
          - "DEC-SVC-EMBED-OPENAI-COMPAT-BACKEND"
      body:
        contains:
          - "OpenAICompatEmbedBackend"
          - "create_openai_compat_backend_from_env"
          - "DEFAULT_EMBED_BACKEND"
          - "DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES"
  - operation: modify
    target: CMP-EMBED-POOL
    details: "Add apps/svc-embed/src/svc_embed/services/openai_compat.py to source_path, update Responsibility for OpenAICompatEmbedBackend and settings validation, and sync Public Surface."
    expect:
      frontmatter:
        source_path:
          - "apps/svc-embed/src/svc_embed/services/openai_compat.py"
      body:
        contains:
          - "OpenAICompatEmbedBackend"
          - "EmbedBatchResult"
          - "create_openai_compat_backend_from_env"
  - operation: modify
    target: CMP-SVC-EMBED-APP
    details: "Document dual-backend dispatch, skipping S3/RustFS sync in openai_compat mode, and additive ReadyResponse.backend in build_svc_embed_app."
    expect:
      body:
        contains:
          - "EMBED_BACKEND=openai_compat"
          - "ReadyResponse"
  - operation: modify
    target: CTR-SVC-EMBED
    details: "Bump CTR-SVC-EMBED and apps/svc-embed/openapi.yaml to 1.1.0 with additive ReadyResponse.backend and backend-agnostic /readyz and POST /v1/embed semantics."
    expect:
      frontmatter:
        version: "1.1.0"
      body:
        contains:
          - "openai_compat"
          - "ReadyResponse"
  - operation: modify
    target: CAP-WARM-EMBEDDING-POOL
    details: "Bump CAP-WARM-EMBEDDING-POOL to 1.2.0, update JTBD for dual backends, and register INV-EMBED-OPENAI-COMPAT-CONTRACT."
    expect:
      frontmatter:
        version: "1.2.0"
        technical.invariants.id:
          - "INV-EMBED-OPENAI-COMPAT-CONTRACT"
      body:
        contains:
          - "INV-EMBED-OPENAI-COMPAT-CONTRACT"
          - "EMBED_BACKEND=openai_compat"
  - operation: add
    target: INV-EMBED-OPENAI-COMPAT-CONTRACT
    details: "Bind INV-EMBED-OPENAI-COMPAT-CONTRACT to apps/svc-embed/tests/test_openai_compat.py::test_openai_compat_backend_contract_security_and_asgi."
    expect:
      frontmatter:
        rule: "EMBED_BACKEND=openai_compat"
        test_binding: "apps/svc-embed/tests/test_openai_compat.py::test_openai_compat_backend_contract_security_and_asgi"
  - operation: modify
    target: CAP-OPERATOR-WEB-CONSOLE
    details: "Bump CAP-OPERATOR-WEB-CONSOLE to 1.3.0 to reflect Compose passthrough and secret isolation for EMBED_UPSTREAM_API_KEY in INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION."
    expect:
      frontmatter:
        version: "1.3.0"
        technical.invariants.id:
          - "INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION"
  - operation: modify
    target: INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION
    details: "Extend deployment isolation rule to assert optional EMBED_BACKEND (default harrier) and EMBED_UPSTREAM_*/EMBED_*_PREFIX passthrough strictly on svc-embed with zero EMBED_UPSTREAM_API_KEY exposure to sibling Compose services."
    expect:
      frontmatter:
        rule: "EMBED_UPSTREAM_API_KEY"
        test_binding: "tests/test_deploy_manifests.py::test_compose_and_kustomize_manifests_valid_and_isolated"
---
# SpecDelta: Add OpenAI-compatible embedding backend to svc-embed

## Problem Statement
`svc-embed` currently supports only the bundled local Harrier ONNX worker pool (`EmbeddingWorkerPool`), requiring RustFS/S3 model seeding and local CPU/ONNX resources even for operators who already run an OpenAI-compatible `/v1/embeddings` provider (OpenAI, Azure OpenAI, Gemini OpenAI-compat, Ollama, vLLM, or Hugging Face TEI). Adding an opt-in `EMBED_BACKEND=openai_compat` backend directly inside `svc-embed` over `httpx` + `orjson` + Python stdlib enables model-agnostic embeddings without violating `POL-ZERO-LLM-SDKS` or changing `api-index`, `worker-indexer`, or `eidos` CLI wire contracts.

## Proposed Specification Changes
- Clarify `POL-ZERO-LLM-SDKS`, `SYS-EIDOS-FACTORY`, `ARCH-EIDOS-FACTORY`, `DOM-REMOTE-INDEXING`, and `PER-DEVELOPER-CLIENT` to reflect `svc-embed`'s dual backends (`harrier` default, `openai_compat` optional with zero LLM SDKs).
- Record `DEC-SVC-EMBED-OPENAI-COMPAT-BACKEND` in `CNT-SVC-EMBED`, extend `CMP-EMBED-POOL` with `apps/svc-embed/src/svc_embed/services/openai_compat.py`, sync `## Public Surface` across `CNT-SVC-EMBED` and `CMP-EMBED-POOL`, and update `CMP-SVC-EMBED-APP` for backend dispatch, skipping S3 model sync in `openai_compat` mode, and additive `ReadyResponse.backend`.
- Bump `CTR-SVC-EMBED` (and `apps/svc-embed/openapi.yaml`) to `1.1.0` for additive `ReadyResponse.backend` (`harrier` | `openai_compat`).
- Bump `CAP-WARM-EMBEDDING-POOL` to `1.2.0` adding `INV-EMBED-OPENAI-COMPAT-CONTRACT`, and bump `CAP-OPERATOR-WEB-CONSOLE` to `1.3.0` extending `INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION` for Compose `EMBED_UPSTREAM_API_KEY` secret isolation.

## Implementation Plan
1. **Settings & OpenAI-Compatible Backend (`CMP-EMBED-POOL`, `CNT-SVC-EMBED`)**:
   - Extend `apps/svc-embed/src/svc_embed/config/settings.py` and `apps/svc-embed/src/svc_embed/config/__init__.py` (`CMP-EMBED-POOL`; `__init__.py` covered via `CNT-SVC-EMBED`) with `EMBED_BACKEND`, `EMBED_UPSTREAM_URL`, `EMBED_UPSTREAM_MODEL`, `EMBED_UPSTREAM_API_KEY` (`repr=False`), `EMBED_UPSTREAM_API_KEY_HEADER`, `EMBED_UPSTREAM_DIMENSIONS`, `EMBED_UPSTREAM_ENCODING_FORMAT`, `EMBED_UPSTREAM_MAX_CONCURRENCY`, `EMBED_QUERY_PREFIX`, and `EMBED_DOC_PREFIX` (preserving raw whitespace).
   - Add `apps/svc-embed/src/svc_embed/services/openai_compat.py` (`CMP-EMBED-POOL`) implementing `OpenAICompatEmbedBackend`, `EmbedBatchResult`, `create_openai_compat_backend_from_env`, and `DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES` strictly via `httpx`, `orjson`, and Python stdlib (`follow_redirects=False`, 16 MiB bounded response cap, bounded concurrency + FIFO queue backpressure, upstream `429`/`503` overload mapping, float-list & base64 float32 decoding sorted by `0..N-1` index, finiteness/dimension checks, L2 normalization, stable `model_id`, and strict API key redaction).
   - Export new symbols from `apps/svc-embed/src/svc_embed/services/__init__.py` and `apps/svc-embed/src/svc_embed/__init__.py` (`CNT-SVC-EMBED`).
2. **HTTP App, Schemas & Contract (`CMP-SVC-EMBED-APP`, `CTR-SVC-EMBED`)**:
   - Add additive `backend: EmbedBackendType = DEFAULT_EMBED_BACKEND` to `ReadyResponse` in `apps/svc-embed/src/svc_embed/api/schemas.py` (`CMP-SVC-EMBED-APP`; body-only schema extension covered via `CMP-SVC-EMBED-APP` and `CTR-SVC-EMBED`) and bump `apps/svc-embed/openapi.yaml` to `1.1.0` (`CTR-SVC-EMBED`).
   - Update `apps/svc-embed/src/svc_embed/api/app.py` (`CMP-SVC-EMBED-APP`) to dispatch `EmbeddingWorkerPool` vs `OpenAICompatEmbedBackend`, skip S3/RustFS `sync_model_cache_from_store` in `openai_compat` mode, emit `ReadyResponse.backend`, and close owned HTTP clients on shutdown.
   - Update `apps/svc-embed/config/.env.example` (covered via `CNT-SVC-EMBED`).
3. **Deployment, UI Copy & Documentation (`INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION`)**:
   - Pass through optional `EMBED_BACKEND:-harrier` and `EMBED_UPSTREAM_*`/`EMBED_*_PREFIX` env vars strictly to `svc-embed` in `deploy/compose/docker-compose.apps.yml` (`INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION`).
   - Update fallback labels in `apps/web-console/app/routes/settings.tsx` to backend-agnostic copy (`body-only; no spec mutation`; `apps/api-index` verified unchanged).
   - Update `README.md`, `apps/svc-embed/docs/*.md`, and `docs/src/**/*.md` (documenting OpenAI, Azure OpenAI, Gemini, Ollama/vLLM/TEI examples, skipped S3 model-seed, K8s NetworkPolicy egress override, and aligning `client-integration.md` `eidos.yaml` to `context.index` + `context.semantic`).
4. **Tests & Governance**:
   - Add `apps/svc-embed/tests/test_openai_compat.py` binding `INV-EMBED-OPENAI-COMPAT-CONTRACT` to `test_openai_compat_backend_contract_security_and_asgi`, update `apps/svc-embed/tests/test_svc_embed.py` (`ReadyResponse.backend`), verify `tests/test_policy_zero_llm_sdks.py` (`INV-POL-ZERO-LLM-SDKS`) stays green without edits, and extend `tests/test_deploy_manifests.py` (`INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION`).
   - Co-evolve living specs, run `eidos delta verify DLT-2027-004-ADD-OPENAI-C2B4 --json`, `eidos drift --uncommitted --json`, adversarial verification, `eidos delta apply DLT-2027-004-ADD-OPENAI-C2B4`, and final post-apply `eidos drift --uncommitted --json`.

## Non-Goals
- No LLM SDK or AI gateway dependencies (`openai`, `anthropic`, `google-genai`, `litellm`, etc.) anywhere (`POL-ZERO-LLM-SDKS`).
- No breaking changes to `POST /v1/embed` wire format, `apps/api-index` (`CTR-API-INDEX`), `apps/worker-indexer`, or default `EMBED_BACKEND=harrier` behavior.
- No changes to Kubernetes base air-gapped `NetworkPolicy` defaults (external HTTPS egress remains an explicit operator overlay/patch when using cloud embedding endpoints).
