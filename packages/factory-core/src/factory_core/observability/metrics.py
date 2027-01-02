"""Zero-dependency thread-safe Prometheus text exposition registry for /metrics endpoints."""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Sequence

CONTENT_TYPE_PROMETHEUS = "text/plain; version=0.0.4; charset=utf-8"
DEFAULT_MAX_SERIES = 4096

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


class _SeriesBudget:
    """Shared cardinality budget tracked under MetricsRegistry's reentrant lock."""

    __slots__ = ("dropped", "max_series", "used")

    def __init__(self, max_series: int) -> None:
        self.max_series = max_series
        self.used = 0
        self.dropped = 0

    def try_claim(self) -> bool:
        if self.used >= self.max_series:
            self.dropped += 1
            return False
        self.used += 1
        return True


class Counter:
    """Monotonically increasing Prometheus counter."""

    metric_type = "counter"

    def __init__(
        self,
        name: str,
        help_text: str,
        labels: tuple[str, ...],
        lock: threading.RLock | threading.Lock,
        *,
        budget: _SeriesBudget | None = None,
    ) -> None:
        self.name = name
        self.help_text = help_text
        self.labels = labels
        self._lock = lock
        self._budget = budget
        self._values: dict[tuple[str, ...], float] = {}
        if not labels:
            self._values[()] = 0.0
            if self._budget is not None:
                self._budget.used += 1

    def _key(self, label_values: dict[str, object]) -> tuple[str, ...]:
        if set(label_values.keys()) != set(self.labels):
            raise ValueError(f"Counter '{self.name}' expects labels {self.labels}, got {tuple(label_values.keys())}.")
        return tuple(str(label_values[k]) for k in self.labels)

    def inc(self, amount: float = 1.0, **label_values: object) -> None:
        if amount < 0 or math.isnan(amount) or math.isinf(amount):
            raise ValueError("Counter increment must be a finite non-negative number.")
        key = self._key(label_values)
        with self._lock:
            if key not in self._values:
                if self._budget is not None and not self._budget.try_claim():
                    return
                self._values[key] = amount
            else:
                self._values[key] += amount

    def render_lines(self) -> list[str]:
        with self._lock:
            items = sorted(self._values.items())
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} counter",
        ]
        for key, value in items:
            lbl_str = _format_labels(self.labels, key)
            lines.append(f"{self.name}{lbl_str} {_format_float(value)}")
        return lines


class Gauge:
    """Prometheus gauge supporting set, inc, and dec."""

    metric_type = "gauge"

    def __init__(
        self,
        name: str,
        help_text: str,
        labels: tuple[str, ...],
        lock: threading.RLock | threading.Lock,
        *,
        budget: _SeriesBudget | None = None,
    ) -> None:
        self.name = name
        self.help_text = help_text
        self.labels = labels
        self._lock = lock
        self._budget = budget
        self._values: dict[tuple[str, ...], float] = {}
        if not labels:
            self._values[()] = 0.0
            if self._budget is not None:
                self._budget.used += 1

    def _key(self, label_values: dict[str, object]) -> tuple[str, ...]:
        if set(label_values.keys()) != set(self.labels):
            raise ValueError(f"Gauge '{self.name}' expects labels {self.labels}, got {tuple(label_values.keys())}.")
        return tuple(str(label_values[k]) for k in self.labels)

    def set(self, value: float, **label_values: object) -> None:
        key = self._key(label_values)
        with self._lock:
            if key not in self._values and self._budget is not None and not self._budget.try_claim():
                return
            self._values[key] = float(value)

    def inc(self, amount: float = 1.0, **label_values: object) -> None:
        key = self._key(label_values)
        with self._lock:
            if key not in self._values:
                if self._budget is not None and not self._budget.try_claim():
                    return
                self._values[key] = float(amount)
            else:
                self._values[key] += amount

    def dec(self, amount: float = 1.0, **label_values: object) -> None:
        self.inc(-amount, **label_values)

    def render_lines(self) -> list[str]:
        with self._lock:
            items = sorted(self._values.items())
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} gauge",
        ]
        for key, value in items:
            lbl_str = _format_labels(self.labels, key)
            lines.append(f"{self.name}{lbl_str} {_format_float(value)}")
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
        lock: threading.RLock | threading.Lock,
        *,
        budget: _SeriesBudget | None = None,
    ) -> None:
        self.name = name
        self.help_text = help_text
        self.labels = labels
        finite_sorted = sorted(set(float(b) for b in buckets if math.isfinite(b)))
        if not finite_sorted:
            raise ValueError("Histogram requires at least one finite bucket boundary.")
        self.buckets: tuple[float, ...] = tuple(finite_sorted)
        self._lock = lock
        self._budget = budget
        self._bucket_counts: dict[tuple[str, ...], list[int]] = {}
        self._sums: dict[tuple[str, ...], float] = {}
        self._counts: dict[tuple[str, ...], int] = {}

    def _key(self, label_values: dict[str, object]) -> tuple[str, ...]:
        if set(label_values.keys()) != set(self.labels):
            raise ValueError(f"Histogram '{self.name}' expects labels {self.labels}, got {tuple(label_values.keys())}.")
        return tuple(str(label_values[k]) for k in self.labels)

    def observe(self, value: float, **label_values: object) -> None:
        if not math.isfinite(value):
            raise ValueError("Histogram observation must be a finite number (not NaN or Inf).")
        key = self._key(label_values)
        with self._lock:
            counts = self._bucket_counts.get(key)
            if counts is None:
                if self._budget is not None and not self._budget.try_claim():
                    return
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
        with self._lock:
            snapshot = [
                (key, list(self._bucket_counts[key]), self._sums[key], self._counts[key])
                for key in sorted(self._bucket_counts.keys())
            ]
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} histogram",
        ]
        for key, counts, total_sum, total_count in snapshot:
            for idx, bound in enumerate(self.buckets):
                lbl_str = _format_labels(self.labels, key, extra=("le", _format_float(bound)))
                lines.append(f"{self.name}_bucket{lbl_str} {counts[idx]}")
            inf_lbl = _format_labels(self.labels, key, extra=("le", "+Inf"))
            lines.append(f"{self.name}_bucket{inf_lbl} {counts[-1]}")
            base_lbl = _format_labels(self.labels, key)
            lines.append(f"{self.name}_sum{base_lbl} {_format_float(total_sum)}")
            lines.append(f"{self.name}_count{base_lbl} {total_count}")
        return lines


class MetricsRegistry:
    """Thread-safe container of Prometheus counters, gauges, and histograms with bounded series cardinality."""

    def __init__(self, *, max_series: int = DEFAULT_MAX_SERIES) -> None:
        if isinstance(max_series, bool) or not isinstance(max_series, int) or max_series < 1:
            raise ValueError("max_series must be a positive integer.")
        self._lock = threading.RLock()
        self._budget = _SeriesBudget(max_series)
        self._metrics: dict[str, Counter | Gauge | Histogram] = {}

    @property
    def max_series(self) -> int:
        return self._budget.max_series

    @property
    def series_count(self) -> int:
        with self._lock:
            return self._budget.used

    @property
    def dropped_series_count(self) -> int:
        with self._lock:
            return self._budget.dropped

    def counter(self, name: str, help_text: str, *, labels: Sequence[str] = ()) -> Counter:
        valid_name = _validate_metric_name(name)
        valid_labels = _validate_label_names(labels)
        with self._lock:
            existing = self._metrics.get(valid_name)
            if existing is not None:
                if not isinstance(existing, Counter) or existing.labels != valid_labels:
                    raise ValueError(f"Metric '{valid_name}' already registered with incompatible type or labels.")
                return existing
            metric = Counter(valid_name, help_text, valid_labels, self._lock, budget=self._budget)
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
            metric = Gauge(valid_name, help_text, valid_labels, self._lock, budget=self._budget)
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
            metric = Histogram(valid_name, help_text, valid_labels, buckets, self._lock, budget=self._budget)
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
    "DEFAULT_MAX_SERIES",
    "Counter",
    "Gauge",
    "Histogram",
    "MetricsRegistry",
]
