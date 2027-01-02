---
type: tech/component
id: CMP-OBSERVABILITY-METRICS
title: "Prometheus Text Registry & JSON Log Formatter"
container: CNT-FACTORY-OBSERVABILITY
status: active
source_path:
  - "packages/factory-core/src/factory_core/observability/metrics.py"
  - "packages/factory-core/src/factory_core/observability/logging.py"
domain: DOM-REMOTE-INDEXING
---
# Component: Prometheus Text Registry & JSON Log Formatter

## Responsibility
Implements the cardinality-capped (`max_series=DEFAULT_MAX_SERIES`), `RLock`-synchronized Prometheus v0.0.4 text-format `MetricsRegistry` (`Counter`, `Gauge`, `Histogram` rejecting `NaN`/`+/-inf` samples and locking `render_lines()`, `CONTENT_TYPE_PROMETHEUS`) with proper label escaping and the `orjson`-backed structured JSON log formatter (`configure_json_logging`, `JsonLogFormatter` sanitizing lone UTF-16 surrogates, preventing `extra` overwrite of reserved keys, and quieting `httpx`/`httpcore` to `WARNING`) used by `api-index`, `svc-embed`, and `worker-indexer`.

## Public Surface
- `MetricsRegistry`
- `Counter`
- `Gauge`
- `Histogram`
- `CONTENT_TYPE_PROMETHEUS`
- `DEFAULT_HISTOGRAM_BUCKETS`
- `DEFAULT_MAX_SERIES`
- `JsonLogFormatter`
- `configure_json_logging`
