---
type: delta/mutation
id: DLT-2027-003-RUN-HARRIER-67C2
title: Run Harrier ONNX directly in svc-embed without eidos wrapper
status: applied
vcs:
  branch: main
  base_commit: d46245d12b4acd3d1c937c599f4d5978f5aa029e
intent:
  kind: enabler
  motivation: "Eliminate the eidos-ai[semantic] /opt/eidos CLI wrapper from svc-embed by loading Harrier ONNX directly via onnxruntime, tokenizers, and numpy in apps/svc-embed, removing the need for an embed-worker CLI command in mchawa/eidos while preserving worker-process crash isolation and keeping api-index, worker-indexer, factory-core, and web-console free of ML/ONNX packages."
decisions:
  - id: DEC-SVC-EMBED-DIRECT-ONNX
    title: "Load Harrier ONNX Directly in apps/svc-embed Worker Subprocesses"
    decision: "Add onnxruntime, tokenizers, and numpy strictly to apps/svc-embed/pyproject.toml, run persistent python -m svc_embed.services.harrier worker subprocesses from svc-embed's own venv, download pinned Harrier artifacts directly via httpx in model_seed, remove /opt/eidos and eidos-ai[semantic] from apps/svc-embed/Dockerfile, and relax POL-ZERO-LLM-SDKS strictly for apps/svc-embed while keeping zero LLM SDKs everywhere and zero ML/ONNX/HF dependencies reachable from factory-core, api-index, worker-indexer, or web-console."
    rationale: "Removes the unnecessary eidos index embed-worker CLI dependency and eidos index semantic setup staging workaround while preserving native ONNX Runtime crash isolation, killable 504 request timeouts, multi-process CPU parallelism, and byte-level vector compatibility with mchawa/eidos EMBEDDING_SCHEMA_VERSION=1."
    rejected_alternatives:
      - option: "Keep /opt/eidos eidos-ai[semantic] subprocess wrapper"
        reason_rejected: "Adds an unnecessary CLI/RPC coupling to mchawa/eidos (requiring an unreleased embed-worker subcommand) even though svc-embed already bundles the exact same ONNX stack."
      - option: "Import eidos-ai[semantic] directly as a Python library in svc-embed"
        reason_rejected: "Still couples svc-embed releases and dependency resolution to eidos-ai rather than owning the inference service directly."
      - option: "Load ONNX in-process inside FastAPI request threads"
        reason_rejected: "Loses native crash containment for ONNX Runtime segfaults/OOMs and prevents forcibly terminating hung batches on 504 request timeouts."
mutations:
  - operation: modify
    target: POL-ZERO-LLM-SDKS
    details: "Allow direct Harrier ONNX runtime deps (onnxruntime, tokenizers, numpy) strictly inside apps/svc-embed while keeping zero LLM SDKs everywhere and zero ML/ONNX/HF dependencies reachable from root/core/api-index/worker-indexer/web-console."
    expect:
      body:
        contains:
          - "apps/svc-embed"
          - "onnxruntime"
        not_contains:
          - "/opt/eidos"
  - operation: modify
    target: INV-POL-ZERO-LLM-SDKS
    details: "Update INV-POL-ZERO-LLM-SDKS rule to enforce zero LLM SDKs everywhere and isolate onnxruntime, tokenizers, and numpy (plus transitive huggingface-hub) strictly to apps/svc-embed."
    expect:
      frontmatter:
        rule: "apps/svc-embed"
        test_binding: "tests/test_policy_zero_llm_sdks.py::test_pyproject_contains_zero_llm_sdk_dependencies"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Update System operating envelope, non-goals, and Eidos companion pin prose to reflect direct ONNX inside svc-embed (no /opt/eidos or eidos-ai[semantic] in svc-embed)."
    expect:
      body:
        contains:
          - "onnxruntime"
        not_contains:
          - "eidos-ai[semantic]==1.4.0"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Update external_systems role for Eidos CLI (worker-indexer only) and replace DEC-ARCH-ISOLATED-EMBED-POOL with direct ONNX runtime in apps/svc-embed worker subprocesses."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-ARCH-ISOLATED-EMBED-POOL"
      body:
        contains:
          - "static portal build in worker-indexer"
        not_contains:
          - "eidos index embed-worker"
  - operation: modify
    target: CNT-SVC-EMBED
    details: "Update runtime, architectural boundary, and Public Surface for direct Harrier ONNX engine/worker (removing DEFAULT_EIDOS_BINARY and /opt/eidos)."
    expect:
      frontmatter:
        runtime: "Python 3.14 / FastAPI / Pydantic v2 / Uvicorn / ONNX Runtime"
      body:
        contains:
          - "HarrierEmbeddingEngine"
          - "download_harrier_artifacts"
        not_contains:
          - "/opt/eidos"
          - "eidos index embed-worker"
  - operation: modify
    target: CMP-EMBED-POOL
    details: "Add apps/svc-embed/src/svc_embed/services/harrier.py to source_path, update responsibility for direct Harrier ONNX worker pool and httpx artifact downloader, and sync Public Surface."
    expect:
      frontmatter:
        source_path:
          - "apps/svc-embed/src/svc_embed/services/harrier.py"
      body:
        contains:
          - "HarrierEmbeddingEngine"
          - "download_harrier_artifacts"
        not_contains:
          - "/opt/eidos"
          - "eidos index embed-worker"
  - operation: modify
    target: CTR-SVC-EMBED
    details: "Update POST /v1/embed description to reference direct Harrier ONNX worker pool instead of /opt/eidos."
    expect:
      body:
        contains:
          - "Harrier ONNX worker pool"
        not_contains:
          - "/opt/eidos"
  - operation: modify
    target: CAP-WARM-EMBEDDING-POOL
    details: "Bump CAP-WARM-EMBEDDING-POOL to 1.1.0 updating JTBD and INV-EMBED-POOL-ISOLATED-RECOVERY wording for python -m svc_embed.services.harrier workers."
    expect:
      frontmatter:
        version: "1.1.0"
        technical.invariants.id:
          - "INV-EMBED-POOL-ISOLATED-RECOVERY"
      body:
        contains:
          - "svc_embed.services.harrier"
        not_contains:
          - "/opt/eidos"
  - operation: modify
    target: INV-EMBED-POOL-ISOLATED-RECOVERY
    details: "Update invariant rule to require K persistent svc_embed.services.harrier worker subprocesses with allowlisted secret-stripped env, 4 MiB limits, bounded stderr drain, timeouts, and crash respawn."
    expect:
      frontmatter:
        rule: "svc_embed.services.harrier"
        test_binding: "apps/svc-embed/tests/test_svc_embed.py::test_embed_pool_concurrency_env_isolation_and_crash_respawn"
  - operation: modify
    target: INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION
    details: "Update invariant rule to reflect direct ONNX in svc-embed Dockerfile (no /opt/eidos or eidos-ai[semantic] in svc-embed) while keeping pinned eidos-ai==1.4.0 in /opt/eidos on worker-indexer."
    expect:
      frontmatter:
        rule: "worker-indexer"
        test_binding: "tests/test_deploy_manifests.py::test_compose_and_kustomize_manifests_valid_and_isolated"
  - operation: modify
    target: CAP-OPERATOR-WEB-CONSOLE
    details: "Bump CAP-OPERATOR-WEB-CONSOLE to 1.2.0 to reflect updated INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION."
    expect:
      frontmatter:
        version: "1.2.0"
        technical.invariants.id:
          - "INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION"
tombstone:
  search_tokens:
    - "DEFAULT_EIDOS_BINARY"
    - "eidos index embed-worker"
    - "eidos-ai[semantic]"
  allowed_reasons:
    - path: "eidos/deltas/"
      reason: "Historical SpecDelta records"
    - path: "eidos/memory/"
      reason: "Archived/historical team memories"
    - path: "eidos/architecture/system-architecture.md"
      reason: "Historical rationale and rejected_alternatives in DEC-ARCH-ISOLATED-EMBED-POOL"
    - path: "tests/test_deploy_manifests.py"
      reason: "Negative assertion confirming eidos-ai[semantic] is absent from Dockerfiles"
    - path: "tests/test_policy_zero_llm_sdks.py"
      reason: "Policy assertion verifying isolation"
---
# SpecDelta: Run Harrier ONNX directly in svc-embed without eidos wrapper

## Problem Statement
`svc-embed` currently installs `eidos-ai[semantic]==1.4.0` inside `/opt/eidos` and shells out to `eidos index embed-worker` (which does not exist in `eidos-ai==1.4.0`) and `eidos index semantic setup` (which ignores `EIDOS_SEMANTIC_MODEL_DIR` and requires a non-Git staging workaround). `svc-embed` can load Harrier ONNX directly using `onnxruntime`, `tokenizers`, and `numpy`, removing the `embed-worker` wrapper requirement from `mchawa/eidos`.

## Proposed Specification Changes
- Relax `POL-ZERO-LLM-SDKS` / `INV-POL-ZERO-LLM-SDKS` strictly for `apps/svc-embed` (`onnxruntime`, `tokenizers`, `numpy`, and transitive `huggingface-hub`), keeping zero LLM SDKs everywhere and zero ML/ONNX/HF dependencies reachable from `factory-core`, `api-index`, `worker-indexer`, or `web-console`.
- Replace `/opt/eidos` `eidos-ai[semantic]==1.4.0` in `CNT-SVC-EMBED`, `CMP-EMBED-POOL`, `CTR-SVC-EMBED`, `CAP-WARM-EMBEDDING-POOL` (`1.1.0`), `ARCH-EIDOS-FACTORY`, `SYS-EIDOS-FACTORY`, and `INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION` (`CAP-OPERATOR-WEB-CONSOLE` `1.2.0`) with direct Harrier ONNX engine/worker (`apps/svc-embed/src/svc_embed/services/harrier.py`) and direct `httpx` artifact downloader (`download_harrier_artifacts`).
- Remove `DEFAULT_EIDOS_BINARY` / `EIDOS_BINARY` / `eidos_binary` from `svc-embed` (`worker-indexer` retains its own `EIDOS_BINARY` and plain `eidos-ai==1.4.0` in `/opt/eidos`).

## Implementation Plan
1. **Dependencies & Lockfile**: Add `onnxruntime>=1.20.0`, `tokenizers>=0.20.0,<2.0`, and `numpy>=1.26.0` to `apps/svc-embed/pyproject.toml` (`POL-ZERO-LLM-SDKS` / `INV-POL-ZERO-LLM-SDKS`) and run `uv lock`.
2. **Direct Harrier ONNX Module**: Create `apps/svc-embed/src/svc_embed/services/harrier.py` (`CMP-EMBED-POOL`) with pinned `HARRIER_*` constants matching `mchawa/eidos` `EMBEDDING_SCHEMA_VERSION=1`, dead-GQA KV-cache protobuf pruning, `HarrierEmbeddingEngine` (supporting `tokenizers` 0.x and 1.x), redirect-safe SHA-256-verified `download_harrier_artifacts()` over `httpx`, and persistent stdio JSON-lines `main()` entrypoint.
3. **Pool, Seeder, Settings, Exports & Container**:
   - Update `apps/svc-embed/src/svc_embed/config/settings.py` & `config/__init__.py` (`CMP-EMBED-POOL`): remove `DEFAULT_EIDOS_BINARY` / `eidos_binary` / `EIDOS_BINARY`.
   - Update `apps/svc-embed/src/svc_embed/services/pool.py` (`CMP-EMBED-POOL`): default worker argv to `[sys.executable, "-m", "svc_embed.services.harrier", "--model-dir", ..., "--variant", ...]`, remove `eidos_binary`, and drop `EIDOS_NO_UPDATE_CHECK` (keep minimal secret-stripped env; intra-op thread capping is configured via `sess_opts.intra_op_num_threads` in `harrier.py`).
   - Update `apps/svc-embed/src/svc_embed/services/model_seed.py` (`CMP-EMBED-POOL`): replace `_run_eidos_semantic_setup` with `download_harrier_artifacts()` (preserving `--local-dir`, `--staging-dir`, atomic payload-first/manifest-last upload, variant guards, and post-publish remote orphan pruning; remove `eidos_binary` / `--eidos-binary`).
   - Update `apps/svc-embed/src/svc_embed/services/__init__.py`, `apps/svc-embed/src/svc_embed/__init__.py`, `apps/svc-embed/src/svc_embed/api/app.py` (telemetry description wording; covered via `CNT-SVC-EMBED` / body-only), `apps/svc-embed/openapi.yaml` (`CTR-SVC-EMBED`), `apps/svc-embed/config/.env.example` (covered via `CNT-SVC-EMBED`), and `apps/svc-embed/Dockerfile` (`INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION`: remove `/opt/eidos` and `uv tool install "eidos-ai[semantic]==1.4.0"`).
   - Update `deploy/k8s/base/model-seed-job.yaml` comment (covered via `INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION`).
4. **Tests**:
   - Update `tests/test_policy_zero_llm_sdks.py` (`INV-POL-ZERO-LLM-SDKS`) with strict transitive `uv.lock` reachability checks proving zero LLM SDKs anywhere and zero ML/ONNX/HF deps reachable from `factory-core`, `api-index`, `worker-indexer`, or `web-console` (allowing `onnxruntime`, `tokenizers`, `numpy` strictly inside `apps/svc-embed`).
   - Update `tests/test_deploy_manifests.py` (`INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION`) to assert `apps/svc-embed/Dockerfile` has no `/opt/eidos` and no `eidos-ai`, while `worker-indexer` keeps plain `eidos-ai==1.4.0` in `/opt/eidos`.
   - Update `apps/svc-embed/tests/test_svc_embed.py` (`INV-EMBED-SVC-DB-FREE-AND-AUTH`, `INV-EMBED-POOL-ISOLATED-RECOVERY`) and `apps/svc-embed/tests/test_model_seed.py` (`INV-EMBED-MODEL-SEED-INTEGRITY`), plus add unit tests covering `harrier.py` (query prefix, GQA pruning, mock ONNX session encoding + L2 normalization, stdio worker loop, redirect/SHA-256 download guards).
5. **Living Specs, Memory & Docs**: Update `POL-ZERO-LLM-SDKS`, `SYS-EIDOS-FACTORY`, `ARCH-EIDOS-FACTORY`, `CNT-SVC-EMBED`, `CMP-EMBED-POOL`, `CTR-SVC-EMBED`, `CAP-WARM-EMBEDDING-POOL`, `CAP-OPERATOR-WEB-CONSOLE`, `apps/web-console/app/routes/settings.tsx` fallback copy (`Isolated Harrier ONNX pool`; body-only), `README.md`, `apps/svc-embed/docs/*.md`, and `docs/src/**/*.md` (including fixing `client-integration.md` to drop `embed-worker` and use exact `HARRIER_MODEL_ID`); archive `MEM-EIDOS-1-4-0-SEMANTIC-SETUP-LACKS-0A18` via `eidos memory` since the workaround is retired.
6. **Verification**: Run `uv run ruff check`, `uv run ruff format --check`, `uv run ty check`, `uv run pytest`, `eidos delta verify`, `eidos delta audit --strict`, adversarial `git diff` review, `eidos delta apply`, and `eidos drift --uncommitted --json`.

## Non-Goals
- No changes to `mchawa/eidos` in this change.
- No changes to `worker-indexer`'s plain `eidos-ai==1.4.0` `/opt/eidos` installation or indexing pipeline.
- No changes to `POST /v1/embed` HTTP wire schema or `model-manifest.json` v1 schema.
- No GPU/CUDA runtime packages (`onnxruntime-gpu`, `torch`).
