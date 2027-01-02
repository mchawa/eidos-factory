# `svc-embed`

DB-free, stateless warm embedding HTTP service (`apps/svc-embed/`, port `8082`) supporting both the default local warm Harrier ONNX worker pool (`EMBED_BACKEND=harrier`) and a model-agnostic OpenAI-compatible HTTP upstream backend (`EMBED_BACKEND=openai_compat`, using plain `httpx` + `orjson` with zero LLM SDKs).

Distribution name: `eidos-factory-svc-embed` · Import root: `svc_embed` · Source docs: `apps/svc-embed/docs/`

## Diátaxis documentation

- **[How-to guides](how-to/index.md)** — run locally with Harrier ONNX or `EMBED_BACKEND=openai_compat` (OpenAI, Azure OpenAI, Gemini, Ollama/vLLM/TEI), seed RustFS/S3 Harrier model caches, and query `/v1/embed`.
- **[Reference](reference/index.md)** — package layout, HTTP endpoints (`CTR-SVC-EMBED` `1.1.0`), environment variables, and Prometheus metrics.
- **[Explanation](explanation/index.md)** — why `svc-embed` stays PostgreSQL-free, isolates Harrier ONNX directly in `apps/svc-embed`, stays zero-LLM-SDK in `openai_compat` mode, and bounds concurrency/backpressure.
