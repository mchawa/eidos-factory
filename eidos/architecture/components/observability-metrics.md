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
Implements the thread-safe Prometheus v0.0.4 text-format `MetricsRegistry` (`Counter`, `Gauge`, `Histogram`, `CONTENT_TYPE_PROMETHEUS`) with proper label escaping and the `orjson`-backed structured JSON log formatter (`configure_json_logging`, `JsonLogFormatter`) used by `api-index`, `svc-embed`, and `worker-indexer`.

## Public Surface
- `MetricsRegistry`
- `Counter`
- `Gauge`
- `Histogram`
- `CONTENT_TYPE_PROMETHEUS`
- `DEFAULT_HISTOGRAM_BUCKETS`
- `JsonLogFormatter`
- `configure_json_logging`
