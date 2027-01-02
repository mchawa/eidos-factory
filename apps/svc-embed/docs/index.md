# `svc-embed`

DB-free, stateless warm Harrier ONNX embedding worker pool HTTP service (`apps/svc-embed/`, port `8082`).

Distribution name: `eidos-factory-svc-embed` · Import root: `svc_embed` · Source docs: `apps/svc-embed/docs/`

## Diátaxis documentation

- **[How-to guides](how-to/index.md)** — run locally, enable optional RustFS/S3 model-cache sync, and query `/v1/embed`.
- **[Reference](reference/index.md)** — package layout, HTTP endpoints (`CTR-SVC-EMBED`), environment variables, and Prometheus metrics.
- **[Explanation](explanation/index.md)** — why `svc-embed` stays PostgreSQL-free, isolates Harrier ONNX directly in `apps/svc-embed`, and bounds worker concurrency.
