"""PostgreSQL-backed circuit breaker and multi-replica LISTEN/NOTIFY SSE event broadcaster."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from eidos_factory.db.repository import (
    DEFAULT_BREAKER_KEY,
    FACTORY_EVENTS_CHANNEL,
    BreakerState,
    CircuitBreakerRecord,
    FactoryStateStore,
    listen_factory_events,
)
from eidos_factory.metrics import WaveCircuitBreaker


class PersistentCircuitBreaker:
    """Shared circuit-breaker adapter backed by FactoryStateStore (PostgreSQL circuit_breaker_state)."""

    def __init__(
        self,
        store: FactoryStateStore,
        *,
        initial_breaker: WaveCircuitBreaker | None = None,
        breaker_key: str = DEFAULT_BREAKER_KEY,
    ) -> None:
        self._store = store
        self._initial_breaker = initial_breaker
        self._breaker_key = breaker_key

    async def _read_record(self) -> CircuitBreakerRecord:
        record = await self._store.get_circuit_breaker(self._breaker_key)
        if record.updated_at is None and self._initial_breaker is not None:
            return CircuitBreakerRecord(
                breaker_key=self._breaker_key,
                state=self._initial_breaker.state,
                manual_override=False,
                failure_rate=self._initial_breaker.failure_rate,
                reason=None,
                updated_by=None,
                updated_at=None,
            )
        return record

    async def state(self) -> BreakerState:
        return (await self._read_record()).state

    async def allow_dispatch(self) -> bool:
        return (await self._read_record()).state != "open"

    async def trip(self, *, actor: str, reason: str) -> dict[str, Any]:
        current = await self._read_record()
        saved = await self._store.set_circuit_breaker(
            self._breaker_key,
            state="open",
            manual_override=True,
            failure_rate=current.failure_rate,
            reason=reason,
            updated_by=actor,
        )
        return self._format(saved)

    async def reset(self, *, actor: str, reason: str) -> dict[str, Any]:
        if self._initial_breaker is not None:
            self._initial_breaker = WaveCircuitBreaker()
        saved = await self._store.set_circuit_breaker(
            self._breaker_key,
            state="closed",
            manual_override=False,
            failure_rate=0.0,
            reason=reason,
            updated_by=actor,
        )
        return self._format(saved)

    async def snapshot(self) -> dict[str, Any]:
        return self._format(await self._read_record())

    @staticmethod
    def _format(record: CircuitBreakerRecord) -> dict[str, Any]:
        return {
            "state": record.state,
            "manual_override": record.manual_override,
            "failure_rate": round(record.failure_rate, 4),
            "reason": record.reason,
            "updated_by": record.updated_by,
            "updated_at": record.updated_at.isoformat() if record.updated_at else None,
        }


class EventBroadcaster:
    """Bounded SSE event fan-out bridged to PostgreSQL LISTEN/NOTIFY or in-process store listeners."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._store_listener_active: bool = False

    @property
    def store_listener_active(self) -> bool:
        return self._store_listener_active

    def set_store_listener_active(self, active: bool) -> None:
        self._store_listener_active = active

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    def publish_raw(self, message: dict[str, Any]) -> None:
        """Broadcast a pre-structured event envelope (e.g., from PostgreSQL NOTIFY) to all SSE subscribers."""
        for queue in list(self._subscribers):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(message)

    def publish(self, event: str, payload: dict[str, Any]) -> None:
        """Broadcast an event envelope constructed locally."""
        self.publish_raw({"event": event, "data": payload, "ts": datetime.now(UTC).isoformat()})


async def run_event_listener_bridge(
    broadcaster: EventBroadcaster,
    *,
    database_url: str | None = None,
    channel: str = FACTORY_EVENTS_CHANNEL,
    stream_factory: Callable[[asyncio.Event], AsyncIterator[dict[str, Any]]] | None = None,
    stop_event: asyncio.Event,
) -> None:
    """Forward cross-process PostgreSQL LISTEN/NOTIFY events into EventBroadcaster until stop_event is set."""
    if stream_factory is not None:
        stream = stream_factory(stop_event)
    elif database_url:
        stream = listen_factory_events(database_url, channel=channel, stop_event=stop_event)
    else:
        return
    try:
        async for message in stream:
            if stop_event.is_set():
                break
            if isinstance(message, dict):
                broadcaster.publish_raw(message)
    except asyncio.CancelledError:
        raise
    finally:
        aclose = getattr(stream, "aclose", None)
        if callable(aclose):
            await aclose()
