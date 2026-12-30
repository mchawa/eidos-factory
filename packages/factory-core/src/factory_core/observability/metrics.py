"""Zero-dependency thread-safe Prometheus text exposition registry for /metrics endpoints."""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Sequence

CONTENT_TYPE_PROMETHEUS = "text/plain; version=0.0.4; charset=utf-8"

DEFAULT_HISTOGRAM_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
)

_METRIC_NAME_RE = re.compile(r"\A[a-zA-Z_:][a-zA-Z0-9_:]*\Z")
_LABEL_NAME_RE = re.compile(r"\A[a-zA-Z_][a-zA-Z0-9_]*\Z")


def _validate_metric_name(name: str) -> str:
    if not _METRIC_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid Prometheus metric name: {name!r}")
    return name


def _validate_label_names(labels: Sequence[str], *, forbid_le: bool = False) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for lbl in labels:
        if not _LABEL_NAME_RE.fullmatch(lbl) or lbl.startswith("__"):
            raise ValueError(f"Invalid Prometheus label name: {lbl!r}")
        if forbid_le and lbl == "le":
            raise ValueError("Histogram label name 'le' is reserved.")
        if lbl in seen:
            raise ValueError(f"Duplicate Prometheus label name: {lbl!r}")
        seen.add(lbl)
        out.append(lbl)
    return tuple(out)


def _escape_help(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\n", "\\n")


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_float(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if value == int(value) and abs(value) < 1e15:
        return f"{int(value)}"
    return f"{value:.12g}"


def _format_labels(
    label_names: tuple[str, ...], label_values: tuple[str, ...], extra: tuple[str, str] | None = None
) -> str:
    pairs = list(zip(label_names, label_values, strict=True))
    if extra is not None:
        pairs.append(extra)
    if not pairs:
        return ""
    body = ",".join(f'{k}="{_escape_label_value(v)}"' for k, v in pairs)
    return "{" + body + "}"


class Counter:
    """Monotonically increasing Prometheus counter."""

    metric_type = "counter"

    def __init__(self, name: str, help_text: str, labels: tuple[str, ...], lock: threading.Lock) -> None:
        self.name = name
        self.help_text = help_text
        self.labels = labels
        self._lock = lock
        self._values: dict[tuple[str, ...], float] = {}
        if not labels:
            self._values[()] = 0.0

    def _key(self, label_values: dict[str, object]) -> tuple[str, ...]:
        if set(label_values.keys()) != set(self.labels):
            raise ValueError(f"Counter '{self.name}' expects labels {self.labels}, got {tuple(label_values.keys())}.")
        return tuple(str(label_values[k]) for k in self.labels)

    def inc(self, amount: float = 1.0, **label_values: object) -> None:
        if amount < 0 or math.isnan(amount) or math.isinf(amount):
            raise ValueError("Counter increment must be a finite non-negative number.")
        key = self._key(label_values)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def render_lines(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} counter",
        ]
        for key in sorted(self._values.keys()):
            lbl_str = _format_labels(self.labels, key)
            lines.append(f"{self.name}{lbl_str} {_format_float(self._values[key])}")
        return lines


class Gauge:
    """Prometheus gauge supporting set, inc, and dec."""

    metric_type = "gauge"

    def __init__(self, name: str, help_text: str, labels: tuple[str, ...], lock: threading.Lock) -> None:
        self.name = name
        self.help_text = help_text
        self.labels = labels
        self._lock = lock
        self._values: dict[tuple[str, ...], float] = {}
        if not labels:
            self._values[()] = 0.0

    def _key(self, label_values: dict[str, object]) -> tuple[str, ...]:
        if set(label_values.keys()) != set(self.labels):
            raise ValueError(f"Gauge '{self.name}' expects labels {self.labels}, got {tuple(label_values.keys())}.")
        return tuple(str(label_values[k]) for k in self.labels)

    def set(self, value: float, **label_values: object) -> None:
        key = self._key(label_values)
        with self._lock:
            self._values[key] = float(value)

    def inc(self, amount: float = 1.0, **label_values: object) -> None:
        key = self._key(label_values)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def dec(self, amount: float = 1.0, **label_values: object) -> None:
        self.inc(-amount, **label_values)

    def render_lines(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} gauge",
        ]
        for key in sorted(self._values.keys()):
            lbl_str = _format_labels(self.labels, key)
            lines.append(f"{self.name}{lbl_str} {_format_float(self._values[key])}")
        return lines


class Histogram:
    """Prometheus cumulative histogram emitting _bucket, _sum, and _count series."""

    metric_type = "histogram"

    def __init__(
        self,
        name: str,
        help_text: str,
        labels: tuple[str, ...],
        buckets: Sequence[float],
        lock: threading.Lock,
    ) -> None:
        self.name = name
        self.help_text = help_text
        self.labels = labels
        finite_sorted = sorted(set(float(b) for b in buckets if math.isfinite(b)))
        if not finite_sorted:
            raise ValueError("Histogram requires at least one finite bucket boundary.")
        self.buckets: tuple[float, ...] = tuple(finite_sorted)
        self._lock = lock
        self._bucket_counts: dict[tuple[str, ...], list[int]] = {}
        self._sums: dict[tuple[str, ...], float] = {}
        self._counts: dict[tuple[str, ...], int] = {}

    def _key(self, label_values: dict[str, object]) -> tuple[str, ...]:
        if set(label_values.keys()) != set(self.labels):
            raise ValueError(f"Histogram '{self.name}' expects labels {self.labels}, got {tuple(label_values.keys())}.")
        return tuple(str(label_values[k]) for k in self.labels)

    def observe(self, value: float, **label_values: object) -> None:
        if math.isnan(value):
            raise ValueError("Histogram observation must not be NaN.")
        key = self._key(label_values)
        with self._lock:
            counts = self._bucket_counts.get(key)
            if counts is None:
                counts = [0] * (len(self.buckets) + 1)
                self._bucket_counts[key] = counts
                self._sums[key] = 0.0
                self._counts[key] = 0
            for idx, bound in enumerate(self.buckets):
                if value <= bound:
                    counts[idx] += 1
            counts[-1] += 1  # +Inf bucket
            self._sums[key] += float(value)
            self._counts[key] += 1

    def render_lines(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} histogram",
        ]
        for key in sorted(self._bucket_counts.keys()):
            counts = self._bucket_counts[key]
            for idx, bound in enumerate(self.buckets):
                lbl_str = _format_labels(self.labels, key, extra=("le", _format_float(bound)))
                lines.append(f"{self.name}_bucket{lbl_str} {counts[idx]}")
            inf_lbl = _format_labels(self.labels, key, extra=("le", "+Inf"))
            lines.append(f"{self.name}_bucket{inf_lbl} {counts[-1]}")
            base_lbl = _format_labels(self.labels, key)
            lines.append(f"{self.name}_sum{base_lbl} {_format_float(self._sums[key])}")
            lines.append(f"{self.name}_count{base_lbl} {self._counts[key]}")
        return lines


class MetricsRegistry:
    """Thread-safe container of Prometheus counters, gauges, and histograms."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._metrics: dict[str, Counter | Gauge | Histogram] = {}

    def counter(self, name: str, help_text: str, *, labels: Sequence[str] = ()) -> Counter:
        valid_name = _validate_metric_name(name)
        valid_labels = _validate_label_names(labels)
        with self._lock:
            existing = self._metrics.get(valid_name)
            if existing is not None:
                if not isinstance(existing, Counter) or existing.labels != valid_labels:
                    raise ValueError(f"Metric '{valid_name}' already registered with incompatible type or labels.")
                return existing
            metric = Counter(valid_name, help_text, valid_labels, self._lock)
            self._metrics[valid_name] = metric
            return metric

    def gauge(self, name: str, help_text: str, *, labels: Sequence[str] = ()) -> Gauge:
        valid_name = _validate_metric_name(name)
        valid_labels = _validate_label_names(labels)
        with self._lock:
            existing = self._metrics.get(valid_name)
            if existing is not None:
                if not isinstance(existing, Gauge) or existing.labels != valid_labels:
                    raise ValueError(f"Metric '{valid_name}' already registered with incompatible type or labels.")
                return existing
            metric = Gauge(valid_name, help_text, valid_labels, self._lock)
            self._metrics[valid_name] = metric
            return metric

    def histogram(
        self,
        name: str,
        help_text: str,
        *,
        labels: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_HISTOGRAM_BUCKETS,
    ) -> Histogram:
        valid_name = _validate_metric_name(name)
        valid_labels = _validate_label_names(labels, forbid_le=True)
        with self._lock:
            existing = self._metrics.get(valid_name)
            if existing is not None:
                if not isinstance(existing, Histogram) or existing.labels != valid_labels:
                    raise ValueError(f"Metric '{valid_name}' already registered with incompatible type or labels.")
                return existing
            metric = Histogram(valid_name, help_text, valid_labels, buckets, self._lock)
            self._metrics[valid_name] = metric
            return metric

    def render_prometheus(self) -> str:
        """Render all registered metrics in deterministic Prometheus text exposition format."""
        with self._lock:
            blocks: list[str] = []
            for name in sorted(self._metrics.keys()):
                blocks.append("\n".join(self._metrics[name].render_lines()))
        return ("\n".join(blocks) + "\n") if blocks else ""


__all__ = [
    "CONTENT_TYPE_PROMETHEUS",
    "DEFAULT_HISTOGRAM_BUCKETS",
    "Counter",
    "Gauge",
    "Histogram",
    "MetricsRegistry",
]
