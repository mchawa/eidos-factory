---
type: tech/container
id: CNT-FACTORY-OBSERVABILITY
title: "Prometheus Metrics, Structured JSON Logging & Version Metadata"
status: active
container_type: library
runtime: "Python 3.14 / orjson"
source_path:
  - "packages/factory-core/src/factory_core/__init__.py"
  - "packages/factory-core/src/factory_core/version.py"
  - "packages/factory-core/src/factory_core/observability"
domain: DOM-REMOTE-INDEXING
tier: core

contracts:
  provides: []
  consumes: []
---
# Container: Prometheus Metrics, Structured JSON Logging & Version Metadata

## Architectural Boundary
Core-tier telemetry and package-version metadata library (base `eidos-factory-core`, zero DB dependencies) shared across `CNT-API-INDEX`, `CNT-SVC-EMBED`, and `CNT-WORKER-INDEXER`. Provides package version metadata (`version.py`), a lightweight thread-safe Prometheus text-exposition v0.0.4 `MetricsRegistry` (`Counter`, `Gauge`, `Histogram`), and structured `orjson` JSON logging (`configure_json_logging`, `JsonLogFormatter`).

## Public Surface
- `CONTENT_TYPE_PROMETHEUS`
- `DEFAULT_HISTOGRAM_BUCKETS`
- `Counter`
- `Gauge`
- `Histogram`
- `JsonLogFormatter`
- `MetricsRegistry`
- `configure_json_logging`
