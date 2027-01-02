"""Tests for factory_core.observability Prometheus metrics exposition and structured JSON logging."""

from __future__ import annotations

import io
import logging
import math
from typing import Any, cast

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
    # M24: httpx/httpcore loggers are quieted to WARNING by default
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING

    # M24: stricter service log level (ERROR) keeps noisy loggers at least as quiet as service level
    configure_json_logging("svc-embed", level="ERROR", stream=io.StringIO())
    assert logging.getLogger("httpx").level == logging.ERROR
    assert logging.getLogger("httpcore").level == logging.ERROR


def test_json_logging_surrogate_safety_and_reserved_field_protection() -> None:
    """Verify M24: lone UTF-16 surrogates never crash orjson, and extra keys cannot overwrite reserved fields."""
    buf = io.StringIO()
    logger = configure_json_logging("svc-\ud800-test", level="INFO", stream=buf)
    logger.info(
        "bad surrogate \ud800 in message",
        extra={
            "timestamp": "1970-01-01T00:00:00Z",
            "level": "FAKE",
            "service": "spoofed-service",
            "logger": "spoofed-logger",
            "exception": "spoofed-exc",
            "safe_extra": "ok-\udc00-val",
            "nested_surrogate": {"k-\ud801": ["v-\udfff"]},
        },
    )
    try:
        raise ValueError("exc-\ud800-boom")
    except ValueError:
        logger.exception("caught \udc00")

    lines = [line for line in buf.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2

    entry1 = orjson.loads(lines[0])
    assert entry1["service"] == "svc-?-test"
    assert entry1["level"] == "INFO"
    assert entry1["timestamp"] != "1970-01-01T00:00:00Z"
    assert entry1["logger"] == "svc-?-test"
    assert entry1["message"] == "bad surrogate ? in message"
    assert "exception" not in entry1
    assert entry1["safe_extra"] == "ok-?-val"
    assert entry1["nested_surrogate"] == {"k-?": ["v-?"]}

    entry2 = orjson.loads(lines[1])
    assert entry2["message"] == "caught ?"
    assert "ValueError: exc-?-boom" in entry2["exception"]

    # Valid non-ASCII UTF-8 (accented chars & emoji) is preserved untouched
    buf_utf8 = io.StringIO()
    logger_utf8 = configure_json_logging("api-index", level="INFO", stream=buf_utf8)
    logger_utf8.info("café 🚀", extra={"tag": "日本語"})
    entry_utf8 = orjson.loads(buf_utf8.getvalue().strip())
    assert entry_utf8["message"] == "café 🚀"
    assert entry_utf8["tag"] == "日本語"


def test_metrics_registry_cardinality_cap_finite_histograms_and_thread_safety() -> None:
    """Verify H2 + L-API-7: max_series cardinality cap, Histogram +/-Inf rejection, and locked render_lines()."""
    import threading

    with pytest.raises(ValueError, match="max_series"):
        MetricsRegistry(max_series=0)
    with pytest.raises(ValueError, match="max_series"):
        MetricsRegistry(max_series=cast(Any, True))

    reg = MetricsRegistry(max_series=4)
    assert reg.max_series == 4
    ctr = reg.counter("req_total", "Requests", labels=("method",))
    gauge = reg.gauge("active_gauge", "Active", labels=("slot",))
    hist = reg.histogram("lat_seconds", "Latency", labels=("op",), buckets=(0.1, 1.0))

    # Consume all 4 series slots across Counter, Gauge, Histogram
    ctr.inc(method="GET")
    ctr.inc(method="POST")
    gauge.set(1.0, slot="a")
    hist.observe(0.05, op="read")
    assert reg.series_count == 4
    assert reg.dropped_series_count == 0

    # Existing series still update even at capacity
    ctr.inc(2.0, method="GET")
    gauge.inc(3.0, slot="a")
    gauge.dec(1.0, slot="a")
    hist.observe(0.5, op="read")
    assert reg.series_count == 4
    assert reg.dropped_series_count == 0

    # New series beyond max_series are safely dropped (no OOM, no exception)
    ctr.inc(method="EVIL_METHOD_1")
    gauge.set(99.0, slot="overflow_set")
    gauge.inc(1.0, slot="overflow_inc")
    hist.observe(0.2, op="overflow_hist")
    assert reg.series_count == 4
    assert reg.dropped_series_count == 4

    rendered = reg.render_prometheus()
    assert 'req_total{method="GET"} 3' in rendered
    assert 'active_gauge{slot="a"} 3' in rendered
    assert "EVIL_METHOD_1" not in rendered
    assert "overflow_set" not in rendered
    assert "overflow_inc" not in rendered
    assert "overflow_hist" not in rendered

    # L-API-7: Histogram.observe rejects NaN, +Inf, and -Inf
    for non_finite in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="finite"):
            hist.observe(non_finite, op="read")

    # L-API-7: Concurrent writes + direct render_lines() + render_prometheus() never race or deadlock
    conc_reg = MetricsRegistry(max_series=1024)
    c_conc = conc_reg.counter("c_conc", "Concurrent counter", labels=("k",))
    g_conc = conc_reg.gauge("g_conc", "Concurrent gauge", labels=("k",))
    h_conc = conc_reg.histogram("h_conc", "Concurrent histogram", labels=("k",), buckets=(0.5, 1.0))
    errors: list[Exception] = []

    def _writer(tid: int) -> None:
        try:
            for i in range(60):
                lbl = f"t{tid}-{i}"
                c_conc.inc(k=lbl)
                g_conc.set(float(i), k=lbl)
                h_conc.observe(0.25, k=lbl)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def _reader() -> None:
        try:
            for _ in range(40):
                c_conc.render_lines()
                g_conc.render_lines()
                h_conc.render_lines()
                conc_reg.render_prometheus()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=_writer, args=(0,)),
        threading.Thread(target=_writer, args=(1,)),
        threading.Thread(target=_reader),
        threading.Thread(target=_reader),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
        assert not t.is_alive(), "Deadlock detected during concurrent metrics render"
    assert errors == []
