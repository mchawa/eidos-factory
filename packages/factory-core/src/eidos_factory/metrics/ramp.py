"""Readiness metrics, concurrency ramp gate (5->25->100->500->1000), and wave circuit breaker."""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

CONCURRENCY_RAMP_LADDER: tuple[int, ...] = (5, 25, 100, 500, 1000)

RampAction = Literal["promote", "hold", "rollback"]
BreakerState = Literal["closed", "open", "half_open"]


def _is_real_int(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int)


def _is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _percentile(values: Sequence[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


@dataclass(frozen=True, slots=True)
class TicketMetricSample:
    """Normalized outcome metrics for a single dispatched ticket attempt."""

    ticket_id: int
    merged: bool
    missed_conflict: bool = False
    reverted: bool = False
    holdout_passed: bool | None = None
    wave_latency_seconds: float | None = None
    total_tokens: int = 0
    compute_seconds: float = 0.0

    def __post_init__(self) -> None:
        if not _is_real_int(self.ticket_id) or self.ticket_id < 1:
            raise ValueError("ticket_id must be a positive integer.")
        if not isinstance(self.merged, bool):
            raise ValueError("merged must be a boolean.")
        if not isinstance(self.missed_conflict, bool) or not isinstance(self.reverted, bool):
            raise ValueError("missed_conflict and reverted must be booleans.")
        if self.reverted and not self.merged:
            raise ValueError("reverted cannot be True when merged is False.")
        if self.holdout_passed is not None and not isinstance(self.holdout_passed, bool):
            raise ValueError("holdout_passed must be a boolean or None.")
        if self.wave_latency_seconds is not None and (
            not _is_finite_number(self.wave_latency_seconds) or self.wave_latency_seconds < 0.0
        ):
            raise ValueError("wave_latency_seconds must be a finite non-negative number or None.")
        if not _is_real_int(self.total_tokens) or self.total_tokens < 0:
            raise ValueError("total_tokens must be a non-negative integer.")
        if not _is_finite_number(self.compute_seconds) or self.compute_seconds < 0.0:
            raise ValueError("compute_seconds must be a finite non-negative number.")


@dataclass(frozen=True, slots=True)
class ReadinessMetrics:
    """Aggregated Phase 4 readiness metrics across a cohort of dispatched tickets."""

    total_tickets: int
    merged_tickets: int
    merge_success_rate: float | None
    p50_wave_latency_seconds: float | None
    p95_wave_latency_seconds: float | None
    missed_conflict_rate: float | None
    revert_rate: float | None
    holdout_runs: int
    holdout_failure_rate: float | None
    tokens_per_merged_pr: float | None
    compute_seconds_per_merged_pr: float | None


@dataclass(frozen=True, slots=True)
class RampThresholds:
    """Thresholds gating concurrency promotion along CONCURRENCY_RAMP_LADDER."""

    min_sample_size: int = 20
    min_merge_success_rate: float = 0.75
    max_missed_conflict_rate: float = 0.05
    max_revert_rate: float = 0.02
    max_holdout_failure_rate: float = 0.05
    max_p95_wave_latency_seconds: float | None = None
    require_holdout: bool = False

    def __post_init__(self) -> None:
        if not _is_real_int(self.min_sample_size) or self.min_sample_size < 1:
            raise ValueError("min_sample_size must be >= 1.")
        if not _is_finite_number(self.min_merge_success_rate) or not (0.0 < self.min_merge_success_rate <= 1.0):
            raise ValueError("min_merge_success_rate must be in (0.0, 1.0].")
        for label, value in (
            ("max_missed_conflict_rate", self.max_missed_conflict_rate),
            ("max_revert_rate", self.max_revert_rate),
            ("max_holdout_failure_rate", self.max_holdout_failure_rate),
        ):
            if not _is_finite_number(value) or not (0.0 <= value <= 1.0):
                raise ValueError(f"{label} must be in [0.0, 1.0].")
        if self.max_p95_wave_latency_seconds is not None and (
            not _is_finite_number(self.max_p95_wave_latency_seconds) or self.max_p95_wave_latency_seconds <= 0.0
        ):
            raise ValueError("max_p95_wave_latency_seconds must be > 0 or None.")
        if not isinstance(self.require_holdout, bool):
            raise ValueError("require_holdout must be a boolean.")


@dataclass(frozen=True, slots=True)
class RampDecision:
    """Recommended concurrency adjustment backed by ReadinessMetrics evidence."""

    action: RampAction
    current_concurrency: int
    recommended_concurrency: int
    reasons: tuple[str, ...]
    metrics: ReadinessMetrics


def compute_readiness_metrics(samples: Sequence[TicketMetricSample]) -> ReadinessMetrics:
    """Compute the 4 core readiness metrics plus revert and holdout failure rates (rejecting duplicate ticket_ids)."""
    total = len(samples)
    if total == 0:
        return ReadinessMetrics(
            total_tickets=0,
            merged_tickets=0,
            merge_success_rate=None,
            p50_wave_latency_seconds=None,
            p95_wave_latency_seconds=None,
            missed_conflict_rate=None,
            revert_rate=None,
            holdout_runs=0,
            holdout_failure_rate=None,
            tokens_per_merged_pr=None,
            compute_seconds_per_merged_pr=None,
        )

    seen_ids: set[int] = set()
    for sample in samples:
        if sample.ticket_id in seen_ids:
            raise ValueError(f"Duplicate ticket_id in metrics samples: {sample.ticket_id}")
        seen_ids.add(sample.ticket_id)

    merged_count = sum(1 for sample in samples if sample.merged)
    missed_conflicts = sum(1 for sample in samples if sample.missed_conflict)
    reverts = sum(1 for sample in samples if sample.reverted)
    latencies = [float(sample.wave_latency_seconds) for sample in samples if sample.wave_latency_seconds is not None]
    holdouts = [sample.holdout_passed for sample in samples if sample.holdout_passed is not None]
    holdout_failures = sum(1 for passed in holdouts if not passed)
    total_tokens = sum(sample.total_tokens for sample in samples)
    total_compute = sum(sample.compute_seconds for sample in samples)

    return ReadinessMetrics(
        total_tickets=total,
        merged_tickets=merged_count,
        merge_success_rate=merged_count / total,
        p50_wave_latency_seconds=_percentile(latencies, 50.0),
        p95_wave_latency_seconds=_percentile(latencies, 95.0),
        missed_conflict_rate=missed_conflicts / total,
        revert_rate=reverts / merged_count if merged_count > 0 else None,
        holdout_runs=len(holdouts),
        holdout_failure_rate=holdout_failures / len(holdouts) if holdouts else None,
        tokens_per_merged_pr=total_tokens / merged_count if merged_count > 0 else None,
        compute_seconds_per_merged_pr=total_compute / merged_count if merged_count > 0 else None,
    )


def evaluate_ramp_gate(
    samples: Sequence[TicketMetricSample],
    *,
    current_concurrency: int,
    thresholds: RampThresholds | None = None,
    circuit_breaker_open: bool = False,
) -> RampDecision:
    """Evaluate whether concurrency should promote, hold, or roll back along CONCURRENCY_RAMP_LADDER."""
    if not _is_real_int(current_concurrency) or current_concurrency not in CONCURRENCY_RAMP_LADDER:
        raise ValueError(f"current_concurrency must be one of {CONCURRENCY_RAMP_LADDER}.")
    if not isinstance(circuit_breaker_open, bool):
        raise ValueError("circuit_breaker_open must be a boolean.")
    cfg = thresholds or RampThresholds()
    metrics = compute_readiness_metrics(samples)
    idx = CONCURRENCY_RAMP_LADDER.index(current_concurrency)
    prev_rung = CONCURRENCY_RAMP_LADDER[max(0, idx - 1)]
    next_rung = CONCURRENCY_RAMP_LADDER[min(len(CONCURRENCY_RAMP_LADDER) - 1, idx + 1)]

    if circuit_breaker_open:
        return RampDecision(
            action="rollback",
            current_concurrency=current_concurrency,
            recommended_concurrency=prev_rung,
            reasons=("circuit_breaker_open",),
            metrics=metrics,
        )

    if metrics.total_tickets < cfg.min_sample_size:
        return RampDecision(
            action="hold",
            current_concurrency=current_concurrency,
            recommended_concurrency=current_concurrency,
            reasons=(f"insufficient_samples:{metrics.total_tickets}<{cfg.min_sample_size}",),
            metrics=metrics,
        )

    hold_reasons: list[str] = []
    rollback_reasons: list[str] = []

    if metrics.merge_success_rate is None or metrics.merge_success_rate < cfg.min_merge_success_rate:
        rate = 0.0 if metrics.merge_success_rate is None else metrics.merge_success_rate
        reason = f"merge_success_rate:{rate:.3f}<{cfg.min_merge_success_rate:.3f}"
        if rate < cfg.min_merge_success_rate - 0.15:
            rollback_reasons.append(reason)
        else:
            hold_reasons.append(reason)

    if metrics.missed_conflict_rate is not None and metrics.missed_conflict_rate > cfg.max_missed_conflict_rate:
        reason = f"missed_conflict_rate:{metrics.missed_conflict_rate:.3f}>{cfg.max_missed_conflict_rate:.3f}"
        if metrics.missed_conflict_rate > cfg.max_missed_conflict_rate * 2.0:
            rollback_reasons.append(reason)
        else:
            hold_reasons.append(reason)

    if metrics.revert_rate is not None and metrics.revert_rate > cfg.max_revert_rate:
        rollback_reasons.append(f"revert_rate:{metrics.revert_rate:.3f}>{cfg.max_revert_rate:.3f}")

    if cfg.require_holdout and metrics.holdout_runs == 0:
        hold_reasons.append("holdout_runs:missing")
    elif (
        metrics.holdout_runs > 0
        and metrics.holdout_failure_rate is not None
        and metrics.holdout_failure_rate > cfg.max_holdout_failure_rate
    ):
        reason = f"holdout_failure_rate:{metrics.holdout_failure_rate:.3f}>{cfg.max_holdout_failure_rate:.3f}"
        if metrics.holdout_failure_rate > cfg.max_holdout_failure_rate * 2.0:
            rollback_reasons.append(reason)
        else:
            hold_reasons.append(reason)

    if cfg.max_p95_wave_latency_seconds is not None:
        if metrics.p95_wave_latency_seconds is None:
            hold_reasons.append("p95_wave_latency_seconds:missing")
        elif metrics.p95_wave_latency_seconds > cfg.max_p95_wave_latency_seconds:
            hold_reasons.append(
                f"p95_wave_latency_seconds:{metrics.p95_wave_latency_seconds:.1f}>{cfg.max_p95_wave_latency_seconds:.1f}"
            )

    if rollback_reasons:
        return RampDecision(
            action="rollback",
            current_concurrency=current_concurrency,
            recommended_concurrency=prev_rung,
            reasons=tuple(rollback_reasons + hold_reasons),
            metrics=metrics,
        )
    if hold_reasons:
        return RampDecision(
            action="hold",
            current_concurrency=current_concurrency,
            recommended_concurrency=current_concurrency,
            reasons=tuple(hold_reasons),
            metrics=metrics,
        )
    if idx == len(CONCURRENCY_RAMP_LADDER) - 1:
        return RampDecision(
            action="hold",
            current_concurrency=current_concurrency,
            recommended_concurrency=current_concurrency,
            reasons=("at_max_concurrency",),
            metrics=metrics,
        )
    return RampDecision(
        action="promote",
        current_concurrency=current_concurrency,
        recommended_concurrency=next_rung,
        reasons=("all_thresholds_met",),
        metrics=metrics,
    )


class WaveCircuitBreaker:
    """Sliding-window circuit breaker pausing ticket dispatch on sustained wave failures."""

    def __init__(
        self,
        *,
        window_size: int = 20,
        min_events: int = 10,
        failure_rate_threshold: float = 0.4,
        cooldown_seconds: float = 300.0,
        probe_timeout_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not _is_real_int(window_size) or window_size < 1:
            raise ValueError("window_size must be >= 1.")
        if not _is_real_int(min_events) or min_events < 1 or min_events > window_size:
            raise ValueError("min_events must be between 1 and window_size.")
        if not _is_finite_number(failure_rate_threshold) or not (0.0 < failure_rate_threshold <= 1.0):
            raise ValueError("failure_rate_threshold must be in (0.0, 1.0].")
        if not _is_finite_number(cooldown_seconds) or cooldown_seconds < 0.0:
            raise ValueError("cooldown_seconds must be >= 0.0.")
        if not _is_finite_number(probe_timeout_seconds) or probe_timeout_seconds <= 0.0:
            raise ValueError("probe_timeout_seconds must be > 0.0.")
        self._window: deque[bool] = deque(maxlen=window_size)
        self._min_events = min_events
        self._threshold = failure_rate_threshold
        self._cooldown_seconds = cooldown_seconds
        self._probe_timeout_seconds = probe_timeout_seconds
        self._clock = clock
        self._state: BreakerState = "closed"
        self._opened_at: float | None = None
        self._probe_in_flight: bool = False
        self._probe_started_at: float | None = None

    def _effective_state(self, now: float) -> BreakerState:
        if self._state == "open" and self._opened_at is not None and now - self._opened_at >= self._cooldown_seconds:
            return "half_open"
        return self._state

    @property
    def state(self) -> BreakerState:
        """Return effective breaker state without mutating internal state."""
        return self._effective_state(self._clock())

    @property
    def failure_rate(self) -> float:
        """Return current rolling failure ratio across buffered events."""
        if not self._window:
            return 0.0
        failures = sum(1 for ok in self._window if not ok)
        return failures / len(self._window)

    def allow_dispatch(self) -> bool:
        """Return True when new tickets may be dispatched (closed or single half_open probe)."""
        now = self._clock()
        current = self._effective_state(now)
        if current == "closed":
            return True
        if current == "half_open":
            if self._state == "open":
                self._state = "half_open"
                self._probe_in_flight = False
                self._probe_started_at = None
            if (
                self._probe_in_flight
                and self._probe_started_at is not None
                and now - self._probe_started_at >= self._probe_timeout_seconds
            ):
                self._probe_in_flight = False
                self._probe_started_at = None
            if not self._probe_in_flight:
                self._probe_in_flight = True
                self._probe_started_at = now
                return True
        return False

    def record_outcome(self, succeeded: bool, *, is_probe: bool | None = None) -> BreakerState:
        """Record one ticket/provider outcome and return the resulting breaker state.

        Stale outcomes arriving while the breaker is ``open`` or non-probe outcomes arriving while
        ``half_open`` are ignored so pre-open in-flight completions cannot corrupt recovery.
        """
        if not isinstance(succeeded, bool):
            raise ValueError("succeeded must be a boolean.")
        if is_probe is not None and not isinstance(is_probe, bool):
            raise ValueError("is_probe must be a boolean or None.")

        now = self._clock()
        current = self._effective_state(now)
        if current == "open":
            return "open"
        if current == "half_open":
            if self._state == "open":
                self._state = "half_open"
                self._probe_in_flight = False
                self._probe_started_at = None
            if not self._probe_in_flight or is_probe is False:
                return "half_open"
            self._probe_in_flight = False
            self._probe_started_at = None
            if succeeded:
                self._window.clear()
                self._opened_at = None
                self._state = "closed"
            else:
                self._opened_at = now
                self._state = "open"
            return self._state

        if is_probe is True:
            return "closed"

        self._window.append(succeeded)
        if len(self._window) >= self._min_events and self.failure_rate >= self._threshold:
            self._opened_at = now
            self._probe_in_flight = False
            self._probe_started_at = None
            self._state = "open"
        return self._state
