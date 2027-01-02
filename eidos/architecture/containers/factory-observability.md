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
Core-tier telemetry and package-version metadata library (base `eidos-factory-core`, zero DB dependencies) shared across `CNT-API-INDEX`, `CNT-SVC-EMBED`, and `CNT-WORKER-INDEXER`. Provides package version metadata (`version.py`), a lightweight cardinality-capped (`max_series=DEFAULT_MAX_SERIES`), `RLock`-synchronized Prometheus text-exposition v0.0.4 `MetricsRegistry` (`Counter`, `Gauge`, `Histogram` rejecting `NaN`/`+/-inf` observations), and structured `orjson` JSON logging (`configure_json_logging`, `JsonLogFormatter` sanitizing lone UTF-16 surrogates, protecting reserved log keys from `extra` overwrite, and quieting `httpx`/`httpcore` to `WARNING`).

## Public Surface
- `CONTENT_TYPE_PROMETHEUS`
- `DEFAULT_HISTOGRAM_BUCKETS`
- `DEFAULT_MAX_SERIES`
- `Counter`
- `Gauge`
- `Histogram`
- `JsonLogFormatter`
- `MetricsRegistry`
- `configure_json_logging`
