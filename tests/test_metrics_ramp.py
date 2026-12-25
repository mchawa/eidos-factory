"""Tests for readiness metrics, CONCURRENCY_RAMP_LADDER gate, and WaveCircuitBreaker."""

from __future__ import annotations

import pytest

from eidos_factory.metrics import (
    CONCURRENCY_RAMP_LADDER,
    RampThresholds,
    TicketMetricSample,
    WaveCircuitBreaker,
    compute_readiness_metrics,
    evaluate_ramp_gate,
)


def _sample(
    ticket_id: int,
    *,
    merged: bool = True,
    missed_conflict: bool = False,
    reverted: bool = False,
    holdout_passed: bool | None = True,
    wave_latency_seconds: float | None = 120.0,
    total_tokens: int = 1000,
    compute_seconds: float = 30.0,
) -> TicketMetricSample:
    return TicketMetricSample(
        ticket_id=ticket_id,
        merged=merged,
        missed_conflict=missed_conflict,
        reverted=reverted,
        holdout_passed=holdout_passed,
        wave_latency_seconds=wave_latency_seconds,
        total_tokens=total_tokens,
        compute_seconds=compute_seconds,
    )


def test_readiness_metrics_and_ramp_gate() -> None:
    """Verify INV-METRICS-RAMP-GATE across CONCURRENCY_RAMP_LADDER promote, hold, rollback, and validation."""
    assert CONCURRENCY_RAMP_LADDER == (5, 25, 100, 500, 1000)

    empty = compute_readiness_metrics([])
    assert empty.total_tickets == 0 and empty.merge_success_rate is None and empty.tokens_per_merged_pr is None

    # Healthy cohort promotes along every rung until 1000
    healthy = [_sample(i, merged=(i <= 18), wave_latency_seconds=float(i * 10)) for i in range(1, 21)]
    metrics = compute_readiness_metrics(healthy)
    assert metrics.total_tickets == 20 and metrics.merged_tickets == 18
    assert metrics.merge_success_rate == pytest.approx(0.9)
    assert metrics.p50_wave_latency_seconds == 100.0
    assert metrics.p95_wave_latency_seconds == 190.0
    assert metrics.tokens_per_merged_pr == pytest.approx(20000 / 18)
    assert metrics.holdout_failure_rate == 0.0

    for current, expected_next in ((5, 25), (25, 100), (100, 500), (500, 1000)):
        dec = evaluate_ramp_gate(healthy, current_concurrency=current)
        assert dec.action == "promote" and dec.recommended_concurrency == expected_next

    at_max = evaluate_ramp_gate(healthy, current_concurrency=1000)
    assert at_max.action == "hold" and at_max.recommended_concurrency == 1000 and "at_max_concurrency" in at_max.reasons

    # Insufficient sample size holds
    small = evaluate_ramp_gate(healthy[:5], current_concurrency=25)
    assert small.action == "hold" and small.recommended_concurrency == 25

    # Open circuit breaker rolls back one rung (floored at 5)
    cb_open = evaluate_ramp_gate(healthy, current_concurrency=100, circuit_breaker_open=True)
    assert cb_open.action == "rollback" and cb_open.recommended_concurrency == 25
    cb_floor = evaluate_ramp_gate(healthy, current_concurrency=5, circuit_breaker_open=True)
    assert cb_floor.action == "rollback" and cb_floor.recommended_concurrency == 5

    # Moderate merge-rate drop holds; severe drop, revert spike, or missed conflict spike rolls back
    borderline = [_sample(i, merged=(i <= 14)) for i in range(1, 21)]
    assert evaluate_ramp_gate(borderline, current_concurrency=25).action == "hold"
    severe = [_sample(i, merged=(i <= 10)) for i in range(1, 21)]
    assert evaluate_ramp_gate(severe, current_concurrency=100).action == "rollback"
    reverted = [_sample(i, reverted=(i == 1)) for i in range(1, 21)]
    assert evaluate_ramp_gate(reverted, current_concurrency=100).action == "rollback"
    conflict_hold = [_sample(i, missed_conflict=(i <= 2)) for i in range(1, 21)]
    assert evaluate_ramp_gate(conflict_hold, current_concurrency=100).action == "hold"
    conflict_rb = [_sample(i, missed_conflict=(i <= 3)) for i in range(1, 21)]
    assert evaluate_ramp_gate(conflict_rb, current_concurrency=100).action == "rollback"
    holdout_fail = [_sample(i, holdout_passed=(i > 2)) for i in range(1, 21)]
    assert evaluate_ramp_gate(holdout_fail, current_concurrency=25).action == "hold"
    holdout_severe = [_sample(i, holdout_passed=(i > 3)) for i in range(1, 21)]
    assert evaluate_ramp_gate(holdout_severe, current_concurrency=100).action == "rollback"
    no_holdout = [_sample(i, holdout_passed=None) for i in range(1, 21)]
    req_holdout_dec = evaluate_ramp_gate(
        no_holdout,
        current_concurrency=25,
        thresholds=RampThresholds(require_holdout=True),
    )
    assert req_holdout_dec.action == "hold" and "holdout_runs:missing" in req_holdout_dec.reasons
    latency_hold = evaluate_ramp_gate(
        healthy,
        current_concurrency=25,
        thresholds=RampThresholds(max_p95_wave_latency_seconds=100.0),
    )
    assert latency_hold.action == "hold" and any("p95_wave_latency_seconds" in r for r in latency_hold.reasons)

    # Duplicate ticket_id samples are rejected instead of distorting metrics
    with pytest.raises(ValueError, match="Duplicate ticket_id"):
        compute_readiness_metrics([_sample(1), _sample(1)])

    # Validation guards reject invalid rungs and bool/negative values
    with pytest.raises(ValueError, match="current_concurrency"):
        evaluate_ramp_gate(healthy, current_concurrency=12)
    with pytest.raises(ValueError, match="ticket_id"):
        TicketMetricSample(ticket_id=True, merged=True)
    with pytest.raises(ValueError, match="wave_latency_seconds"):
        TicketMetricSample(ticket_id=1, merged=True, wave_latency_seconds=-1.0)
    with pytest.raises(ValueError, match="min_merge_success_rate"):
        RampThresholds(min_merge_success_rate=0.0)
    with pytest.raises(ValueError, match="reverted"):
        TicketMetricSample(ticket_id=1, merged=False, reverted=True)
    with pytest.raises(ValueError, match="wave_latency_seconds"):
        TicketMetricSample(ticket_id=1, merged=True, wave_latency_seconds=float("nan"))
    with pytest.raises(ValueError, match="compute_seconds"):
        TicketMetricSample(ticket_id=1, merged=True, compute_seconds=float("inf"))
    with pytest.raises(ValueError, match="compute_seconds"):
        TicketMetricSample(ticket_id=1, merged=True, compute_seconds=10**400)
    no_latency = [_sample(i, wave_latency_seconds=None) for i in range(1, 21)]
    missing_lat_dec = evaluate_ramp_gate(
        no_latency,
        current_concurrency=25,
        thresholds=RampThresholds(max_p95_wave_latency_seconds=60.0),
    )
    assert missing_lat_dec.action == "hold" and "p95_wave_latency_seconds:missing" in missing_lat_dec.reasons


def test_wave_circuit_breaker_transitions() -> None:
    """Verify INV-CIRCUIT-BREAKER-TRIPS: closed -> open -> single half_open probe -> closed/open, probe timeout, and stale outcomes."""
    now = [0.0]
    breaker = WaveCircuitBreaker(
        window_size=5,
        min_events=4,
        failure_rate_threshold=0.5,
        cooldown_seconds=60.0,
        probe_timeout_seconds=30.0,
        clock=lambda: now[0],
    )
    assert breaker.state == "closed" and breaker.allow_dispatch() is True
    assert breaker.record_outcome(False) == "closed"
    assert breaker.record_outcome(False) == "closed"
    assert breaker.record_outcome(True) == "closed"
    assert breaker.record_outcome(False) == "open"
    assert breaker.allow_dispatch() is False

    # Stale outcomes arriving while open are ignored without mutating window
    rate_before = breaker.failure_rate
    assert breaker.record_outcome(True) == "open"
    assert breaker.failure_rate == rate_before

    # Reading .state after cooldown is genuinely side-effect-free (does not mutate _state)
    now[0] = 61.0
    assert breaker.state == "half_open"
    assert breaker._state == "open"
    now[0] = 59.0
    assert breaker.state == "open"
    now[0] = 61.0
    assert breaker.state == "half_open"
    assert breaker.record_outcome(True) == "half_open"  # no probe dispatched yet -> ignored
    assert breaker.allow_dispatch() is True
    assert breaker.allow_dispatch() is False
    assert breaker.record_outcome(True, is_probe=False) == "half_open"  # explicitly non-probe -> ignored

    # Probe timeout automatically releases a wedged half_open probe
    now[0] = 92.0
    assert breaker.allow_dispatch() is True
    assert breaker.allow_dispatch() is False
    assert breaker.record_outcome(False, is_probe=True) == "open"
    assert breaker.allow_dispatch() is False

    # Second cooldown + successful probe recovers to closed and clears rolling window
    now[0] = 153.0
    assert breaker.state == "half_open" and breaker.allow_dispatch() is True
    assert breaker.record_outcome(True, is_probe=True) == "closed"
    assert breaker.failure_rate == 0.0
    # Late failure from an earlier timed-out probe arriving after close must not pollute the cleared window
    assert breaker.record_outcome(False, is_probe=True) == "closed"
    assert breaker.failure_rate == 0.0

    with pytest.raises(ValueError, match="min_events"):
        WaveCircuitBreaker(window_size=3, min_events=5)
    with pytest.raises(ValueError, match="failure_rate_threshold"):
        WaveCircuitBreaker(failure_rate_threshold=0.0)
    with pytest.raises(ValueError, match="probe_timeout_seconds"):
        WaveCircuitBreaker(probe_timeout_seconds=0.0)
