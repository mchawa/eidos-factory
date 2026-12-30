"""Tests for factory_core.observability Prometheus metrics exposition and structured JSON logging."""

from __future__ import annotations

import io
import logging
import math

import orjson
import pytest

from factory_core.observability import (
    CONTENT_TYPE_PROMETHEUS,
    MetricsRegistry,
    configure_json_logging,
)


def test_prometheus_metrics_registry_counters_gauges_histograms_and_escaping() -> None:
    """Verify Counter, Gauge, Histogram exposition, label escaping, validation, and idempotent re-registration."""
    assert "text/plain" in CONTENT_TYPE_PROMETHEUS
    reg = MetricsRegistry()
    assert reg.render_prometheus() == ""

    req_counter = reg.counter("http_requests_total", "Total HTTP requests\nper route", labels=("route", "status"))
    # Idempotent re-register returns same instance
    assert reg.counter("http_requests_total", "same", labels=("route", "status")) is req_counter
    req_counter.inc(route='/v1/repos/"quoted"', status=200)
    req_counter.inc(2.5, route="/v1/embed", status=503)

    unlabeled = reg.counter("worker_restarts_total", "Worker respawns")
    unlabeled.inc()

    queue_gauge = reg.gauge("index_jobs_depth", "Current jobs by state", labels=("state",))
    queue_gauge.set(4, state="queued")
    queue_gauge.inc(2, state="queued")
    queue_gauge.dec(1, state="queued")
    queue_gauge.set(math.nan, state="nan_probe")
    queue_gauge.set(math.inf, state="inf_probe")
    queue_gauge.set(-math.inf, state="ninf_probe")

    lat_hist = reg.histogram("embed_duration_seconds", "Embedding latency", labels=("op",), buckets=(0.1, 0.5, 1.0))
    lat_hist.observe(0.05, op="query")
    lat_hist.observe(0.4, op="query")
    lat_hist.observe(2.0, op="query")

    rendered = reg.render_prometheus()
    assert "# HELP http_requests_total Total HTTP requests\\nper route" in rendered
    assert "# TYPE http_requests_total counter" in rendered
    assert 'http_requests_total{route="/v1/repos/\\"quoted\\"",status="200"} 1' in rendered
    assert 'http_requests_total{route="/v1/embed",status="503"} 2.5' in rendered
    assert "worker_restarts_total 1" in rendered
    assert 'index_jobs_depth{state="queued"} 5' in rendered
    assert 'index_jobs_depth{state="nan_probe"} NaN' in rendered
    assert 'index_jobs_depth{state="inf_probe"} +Inf' in rendered
    assert 'index_jobs_depth{state="ninf_probe"} -Inf' in rendered
    assert 'embed_duration_seconds_bucket{op="query",le="0.1"} 1' in rendered
    assert 'embed_duration_seconds_bucket{op="query",le="0.5"} 2' in rendered
    assert 'embed_duration_seconds_bucket{op="query",le="1"} 2' in rendered
    assert 'embed_duration_seconds_bucket{op="query",le="+Inf"} 3' in rendered
    assert 'embed_duration_seconds_sum{op="query"} 2.45' in rendered
    assert 'embed_duration_seconds_count{op="query"} 3' in rendered

    # Validation & conflict guards
    with pytest.raises(ValueError, match="metric name"):
        reg.counter("123-bad", "bad")
    with pytest.raises(ValueError, match="label name"):
        reg.counter("good_name", "bad", labels=("__reserved",))
    with pytest.raises(ValueError, match="reserved"):
        reg.histogram("bad_hist", "bad", labels=("le",))
    with pytest.raises(ValueError, match="Duplicate"):
        reg.gauge("dup_lbl", "bad", labels=("a", "a"))
    with pytest.raises(ValueError, match="incompatible"):
        reg.gauge("http_requests_total", "conflict", labels=("route", "status"))
    with pytest.raises(ValueError, match="non-negative"):
        req_counter.inc(-1.0, route="/", status=200)
    with pytest.raises(ValueError, match="expects labels"):
        req_counter.inc(route="/")
    with pytest.raises(ValueError, match="NaN"):
        lat_hist.observe(math.nan, op="query")
    with pytest.raises(ValueError, match="finite bucket"):
        reg.histogram("empty_b", "bad", buckets=(math.inf,))


def test_configure_json_logging_sanitizes_extra_and_exceptions() -> None:
    """Verify JsonLogFormatter outputs valid orjson JSON lines with sanitized floats, large ints, and tracebacks."""
    buf = io.StringIO()
    logger = configure_json_logging("api-index", level="DEBUG", stream=buf)
    logger.info(
        "snapshot served",
        extra={
            "repo_id": 42,
            "latency": math.nan,
            "inf_val": math.inf,
            "huge_int": 2**80,
            "nested": {"ok": True, 1: [1, math.inf]},
            "custom_obj": object(),
        },
    )
    try:
        raise RuntimeError("boom-trace")
    except RuntimeError:
        logger.exception("request failed")

    lines = [line for line in buf.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2

    entry1 = orjson.loads(lines[0])
    assert entry1["service"] == "api-index"
    assert entry1["level"] == "INFO"
    assert entry1["message"] == "snapshot served"
    assert entry1["repo_id"] == 42
    assert entry1["latency"] == "nan"
    assert entry1["inf_val"] == "inf"
    assert entry1["huge_int"] == str(2**80)
    assert entry1["nested"] == {"ok": True, "1": [1, "inf"]}

    entry2 = orjson.loads(lines[1])
    assert entry2["level"] == "ERROR"
    assert "RuntimeError: boom-trace" in entry2["exception"]

    # Invalid LOG_LEVEL falls back cleanly to INFO
    buf2 = io.StringIO()
    logger2 = configure_json_logging("svc-embed", level="NOT_A_LEVEL", stream=buf2)
    assert logger2.level == logging.INFO
