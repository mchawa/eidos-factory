---
type: tech/component
id: CMP-INDEX-EMBEDDING-SERVER
title: "Warm Harrier ONNX Subprocess Embedding Server"
container: CNT-FACTORY-INDEX-SERVICE
status: active
source_path: "apps/index-service/src/index_service/services/embeddings.py"
domain: DOM-ORCHESTRATION
---
# Component: Warm Harrier ONNX Subprocess Embedding Server

## Responsibility
Manages a single shared persistent stdio JSON-lines worker subprocess (`eidos index embed-worker --model-dir <PATH>`, invoked with `shell=False` and an allowlisted minimal environment stripping `FACTORY_API_TOKEN`, `INDEX_READ_TOKEN`, forge credentials, and DSNs) launched from `/opt/eidos` inside `CNT-FACTORY-INDEX-SERVICE`. Keeps `apps/index-service/pyproject.toml` and workspace `uv.lock` completely free of `huggingface-hub`, `tokenizers`, and `onnxruntime` (preserving `INV-POL-ZERO-LLM-SDKS`). Validates inputs under strict bounds (`DEFAULT_MAX_EMBED_BATCH_SIZE = 16`, `DEFAULT_MAX_EMBED_TEXT_CHARS = 16384`, boolean `is_query` query-vs-document formatting), guards concurrency via an `asyncio.Semaphore` (`DEFAULT_MAX_CONCURRENT_EMBEDS = 4`) and pipe lock, retries once on transient worker pipe crashes, enforces `DEFAULT_EMBED_TIMEOUT_SECONDS = 30.0`, supports dynamic `configure()` toggling via `/v1/admin/config`, and fails gracefully with HTTP `503` (`EmbeddingServerError`) when disabled or when Harrier ONNX weights are unavailable.

## Key Responsibilities & Collaborators
- **Primary Role**: Owns `EmbeddingServer` lifecycle, input validation, `is_query=true|false` request framing, little-endian float32 base64 vector pass-through, and clean `aclose()` shutdown.
- **Collaborators**: Wired into `CMP-INDEX-SERVICE-CLIENT` (`POST /v1/embed`, `/healthz` readiness reporting, and `PUT /v1/admin/config` dynamic toggles) and instantiated by `CMP-FACTORY-CLI-APP` (`serve-index`).

## Public Surface
- `DEFAULT_EMBED_TIMEOUT_SECONDS`
- `DEFAULT_MAX_CONCURRENT_EMBEDS`
- `DEFAULT_MAX_EMBED_BATCH_SIZE`
- `DEFAULT_MAX_EMBED_TEXT_CHARS`
- `EmbeddingServer`
- `EmbeddingServerError`

## Design Constraints & Operational Notes
- **Isolated Subprocess Boundary**: All ONNX Runtime and Harrier tokenization dependencies remain isolated inside `/opt/eidos` (`"eidos-ai[semantic]==1.2.0"`), never entering the `eidos-factory` workspace dependency graph.
- **Bounded Resources**: Rejects empty/non-string batches, batches larger than `max_batch_size`, and strings exceeding `max_text_chars` with HTTP `400` (`EmbeddingServerError`) before writing to the worker pipe.
