# `api-index`

Stateless HTTP API service (`apps/api-index/`, port `8081`) distributing immutable compressed per-branch Eidos SQLite snapshots, serving sandboxed static Eidos Portals, proxying warm embeddings to `svc-embed` (Harrier ONNX or OpenAI-compatible HTTP upstream), ingesting GitHub/GitLab push webhooks, and serving the `/v1/admin/*` management API (including credential profiles and org/group discovery sources) for `web-console`.

Distribution name: `eidos-factory-api-index` · Import root: `api_index` · Source docs: `apps/api-index/docs/`

## Diátaxis documentation

- **[How-to guides](how-to/index.md)** — run `api-index` locally, configure S3/RustFS presigned redirects, and run the test suite.
- **[Reference](reference/index.md)** — HTTP endpoints (`CTR-API-INDEX`), headers, environment variables, and Python exports.
- **[Explanation](explanation/index.md)** — why `api-index` stays 100% stateless with zero `git`, zero `eidos` CLI, and zero ONNX weights.
