---
type: product/capability
id: CAP-WARM-EMBEDDING-POOL
title: "DB-Free Warm Embedding Pool (Harrier ONNX & OpenAI-Compatible)"
domain: DOM-REMOTE-INDEXING
status: active
version: "1.2.1"

business:
  personas:
    - eidos/personas/developer-client.md
    - eidos/personas/factory-operator.md
  policies:
    - eidos/policies/zero-llm-sdks.md
    - eidos/policies/security-scope.md

technical:
  containers:
    - "CNT-SVC-EMBED"
    - "CNT-API-INDEX"
    - "CNT-FACTORY-STORAGE"
  components:
    - "CMP-EMBED-POOL"
    - "CMP-SVC-EMBED-APP"
    - "CMP-API-INDEX-APP"
    - "CMP-SNAPSHOT-STORE"
  contracts:
    - "CTR-SVC-EMBED"
    - "CTR-API-INDEX"
  invariants:
    - id: INV-EMBED-SVC-DB-FREE-AND-AUTH
      rule: "svc-embed must remain 100% PostgreSQL-free, run Harrier startup sync and warmup in a non-blocking supervised background task so /healthz returns 200 while /readyz stays 503 until ready, enforce constant-time EMBED_INTERNAL_TOKEN Bearer auth on POST /v1/embed (401), enforce extra=forbid, batch (1..16), text length (<=16384), serialized/body size (<=256 KiB -> 413/400), and bounded pending queue backpressure (503 + Retry-After), and degrade gracefully with 503 when disabled or weights are unavailable."
      test_binding: "apps/svc-embed/tests/test_svc_embed.py::test_svc_embed_internal_auth_bounds_and_503_degradation"
    - id: INV-EMBED-POOL-ISOLATED-RECOVERY
      rule: "EmbeddingWorkerPool must run K persistent python -m svc_embed.services.harrier worker subprocesses with allowlisted secret-stripped environments (propagating cgroup-aware ONNX/OMP/OPENBLAS/MKL thread caps and TOKENIZERS_PARALLELISM=false, inter_op_num_threads=1), 4 MiB StreamReader limits, bounded stderr draining, concurrent dispatch preferring ready slots over dead/backoff slots, a single end-to-end request_timeout_seconds deadline (504 + respawn), and automatic crash and dead-on-boot slot recovery."
      test_binding: "apps/svc-embed/tests/test_svc_embed.py::test_embed_pool_concurrency_env_isolation_and_crash_respawn"
    - id: INV-API-EMBED-PROXY-AUTH-RATELIMIT
      rule: "POST /v1/embed on api-index must authenticate DB/admin Bearer tokens, enforce per-token rate limits (429 + Retry-After) and 256 KiB payload caps (413), forward requests to internal svc-embed using EMBED_INTERNAL_TOKEN with trust_env=False without leaking client tokens, and propagate sanitized 503/504 errors without exposing internal host/port details."
      test_binding: "apps/api-index/tests/test_embed_proxy.py::test_embed_proxy_auth_rate_limit_and_internal_token_forwarding"
    - id: INV-EMBED-MODEL-SEED-INTEGRITY
      rule: "model_seed must idempotently populate EMBED_MODEL_S3_PREFIX using atomic payload-first, model-manifest.json-last ordering (never publishing a manifest on partial upload, validating VARIANT_FILES including fp32 onnx/model.onnx_data_1 and honoring EMBED_SEED_STORAGE_WAIT_SECONDS), and sync_model_cache_from_store must validate manifest path safety, symlinks, presence, sizes, and SHA-256 checksums via temp-file replacement—failing closed without warming workers or passing /readyz on corrupted, partial, or (under HF_HUB_OFFLINE=1) unmanifested or missing/invalid-storage-env uploads."
      test_binding: "apps/svc-embed/tests/test_model_seed.py::test_model_seed_atomic_idempotent_and_integrity_verification"
    - id: INV-EMBED-OPENAI-COMPAT-CONTRACT
      rule: "When EMBED_BACKEND=openai_compat, svc-embed must skip S3/RustFS model-cache sync, validate EMBED_UPSTREAM_URL (blocking non-HTTP(S), control chars, whitespace, fragments, backslashes, and embedded credentials while permitting Azure query strings) and printable ASCII API keys/header tokens, enforce follow_redirects=False and bounded response reads (16 MiB cap), preserve raw EMBED_QUERY_PREFIX/EMBED_DOC_PREFIX whitespace, decode float-list and base64 float32 responses sorted by unique 0..N-1 indices with finiteness/dimension checks and L2 normalization, maintain stable model_id and additive ReadyResponse.backend across /readyz and POST /v1/embed, enforce bounded concurrency and pending queue backpressure (503 + Retry-After), redact API keys from repr/errors/logs, and use zero LLM SDKs (httpx + orjson + stdlib only)."
      test_binding: "apps/svc-embed/tests/test_openai_compat.py::test_openai_compat_backend_contract_security_and_asgi"
---
# Capability: DB-Free Warm Embedding Pool (Harrier ONNX & OpenAI-Compatible)

## Job To Be Done (JTBD)
Serve low-latency embeddings to both external [`PER-DEVELOPER-CLIENT`](../../../personas/developer-client.md) callers (proxied and rate-limited via `CNT-API-INDEX` `POST /v1/embed`) and internal `CNT-WORKER-INDEXER` batch indexing jobs through horizontally autoscaled, 100% DB-free `CNT-SVC-EMBED` pods running either the default warm pool of `K` direct `python -m svc_embed.services.harrier` ONNX worker subprocesses (with manifest-verified air-gapped RustFS/S3 model-cache startup sync seeded once via `python -m svc_embed.services.model_seed`) or an optional model-agnostic OpenAI-compatible HTTP upstream backend (`EMBED_BACKEND=openai_compat` over `httpx` + `orjson`, requiring zero S3 model seeding and zero LLM SDKs).

## Active Invariants
- `INV-EMBED-SVC-DB-FREE-AND-AUTH`
- `INV-EMBED-POOL-ISOLATED-RECOVERY`
- `INV-API-EMBED-PROXY-AUTH-RATELIMIT`
- `INV-EMBED-MODEL-SEED-INTEGRITY`
- `INV-EMBED-OPENAI-COMPAT-CONTRACT`
