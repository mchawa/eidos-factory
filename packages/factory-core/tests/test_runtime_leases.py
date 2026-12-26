"""Tests for atomic runtime_leases provider, agent, and ceiling enforcement (INV-RUNTIME-LEASE-CAPS)."""

from __future__ import annotations

import asyncio
import os

from sqlalchemy import text

from factory_core.db import InMemoryFactoryStateStore, PostgresFactoryStateStore, create_postgres_engine, run_upgrade


def test_runtime_leases_enforce_provider_agent_and_ceiling_caps() -> None:
    """Verify INV-RUNTIME-LEASE-CAPS on InMemoryFactoryStateStore (and live PG 18 when env var is set)."""

    async def _exercise_memory() -> None:
        store = InMemoryFactoryStateStore()
        events: list[dict[str, object]] = []
        store.add_event_listener(events.append)

        # Provider cap=2, agent cap=1, global ceiling=2
        assert (
            await store.acquire_runtime_lease(
                "l1",
                provider_name="openai",
                provider_max_concurrent=2,
                agent_profile_id=10,
                agent_max_concurrent=1,
                ceiling=2,
                worker_id="w1",
                ttl_seconds=60,
            )
            is True
        )
        # Same agent hits agent_max_concurrent=1
        assert (
            await store.acquire_runtime_lease(
                "l2",
                provider_name="openai",
                provider_max_concurrent=2,
                agent_profile_id=10,
                agent_max_concurrent=1,
                ceiling=2,
                worker_id="w2",
                ttl_seconds=60,
            )
            is False
        )
        # Different agent succeeds under provider cap=2 and ceiling=2
        assert (
            await store.acquire_runtime_lease(
                "l2",
                provider_name="openai",
                provider_max_concurrent=2,
                agent_profile_id=11,
                agent_max_concurrent=2,
                ceiling=2,
                worker_id="w2",
                ttl_seconds=60,
            )
            is True
        )
        # Global ceiling=2 blocks even another provider
        assert (
            await store.acquire_runtime_lease(
                "l3",
                provider_name="anthropic",
                provider_max_concurrent=5,
                agent_profile_id=12,
                agent_max_concurrent=5,
                ceiling=2,
                worker_id="w3",
                ttl_seconds=60,
            )
            is False
        )
        # Heartbeat enforces worker_id ownership
        assert await store.heartbeat_runtime_lease("l1", worker_id="wrong", ttl_seconds=60) is False
        assert await store.heartbeat_runtime_lease("l1", worker_id="w1", ttl_seconds=60) is True
        # Re-acquire by same worker_id is idempotent
        assert (
            await store.acquire_runtime_lease(
                "l1",
                provider_name="openai",
                provider_max_concurrent=2,
                agent_profile_id=10,
                agent_max_concurrent=1,
                ceiling=2,
                worker_id="w1",
                ttl_seconds=60,
            )
            is True
        )
        # Release frees slot and emits compact lease_changed event
        assert await store.release_runtime_lease("l1", worker_id="wrong") is False
        assert await store.release_runtime_lease("l1", worker_id="w1") is True
        assert (
            await store.acquire_runtime_lease(
                "l3",
                provider_name="anthropic",
                provider_max_concurrent=5,
                agent_profile_id=12,
                agent_max_concurrent=5,
                ceiling=2,
                worker_id="w3",
                ttl_seconds=60,
            )
            is True
        )
        assert any(ev.get("event") == "lease_changed" for ev in events)

    asyncio.run(_exercise_memory())

    dsn = os.environ.get("EIDOS_FACTORY_TEST_DATABASE_URL", "").strip()
    if not dsn:
        return
    run_upgrade("head", database_url=dsn)

    async def _exercise_pg() -> None:
        engine = create_postgres_engine(dsn)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "TRUNCATE TABLE runtime_leases, allocation_rules, agent_profile_mcps, "
                        "agent_profile_revisions, agent_profiles, mcp_servers, harness_configs, "
                        "provider_configs, factory_settings RESTART IDENTITY CASCADE"
                    )
                )
            store = PostgresFactoryStateStore(engine)
            await store.ensure_default_harness(name="goose", image="img:0.1")
            await store.upsert_provider("openai", api_key_env="OPENAI_API_KEY", max_concurrent_runs=2)
            ag = await store.create_agent_profile(
                slug="cap-one",
                display_name="Cap One",
                role="builder",
                harness_name="goose",
                provider_name="openai",
                model="gpt-5",
                max_concurrent_runs=1,
                prompt_body="Build",
            )
            # Race 5 concurrent lease acquires against agent cap=1 on live PostgreSQL 18
            results = await asyncio.gather(
                *[
                    store.acquire_runtime_lease(
                        f"race-{i}",
                        provider_name="openai",
                        provider_max_concurrent=2,
                        agent_profile_id=ag.id,
                        agent_max_concurrent=1,
                        ceiling=5,
                        worker_id=f"w-{i}",
                        ttl_seconds=60,
                    )
                    for i in range(5)
                ]
            )
            assert sum(1 for r in results if r) == 1
            winner = f"race-{results.index(True)}"
            winner_worker = f"w-{results.index(True)}"
            assert await store.heartbeat_runtime_lease(winner, worker_id="wrong", ttl_seconds=60) is False
            assert await store.heartbeat_runtime_lease(winner, worker_id=winner_worker, ttl_seconds=60) is True
            # Same-worker re-acquire is idempotent
            assert (
                await store.acquire_runtime_lease(
                    winner,
                    provider_name="openai",
                    provider_max_concurrent=2,
                    agent_profile_id=ag.id,
                    agent_max_concurrent=1,
                    ceiling=5,
                    worker_id=winner_worker,
                    ttl_seconds=60,
                )
                is True
            )
            # Global ceiling=1 rejects unrelated agent lease
            assert (
                await store.acquire_runtime_lease(
                    "ceil-blocked",
                    provider_name="openai",
                    provider_max_concurrent=2,
                    agent_profile_id=None,
                    agent_max_concurrent=None,
                    ceiling=1,
                    worker_id="w-ceil",
                    ttl_seconds=60,
                )
                is False
            )
            # Provider cap=1 rejects unrelated agent lease
            assert (
                await store.acquire_runtime_lease(
                    "prov-blocked",
                    provider_name="openai",
                    provider_max_concurrent=1,
                    agent_profile_id=None,
                    agent_max_concurrent=None,
                    ceiling=5,
                    worker_id="w-prov",
                    ttl_seconds=60,
                )
                is False
            )
            # Expired lease is reclaimed automatically on next acquire
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE runtime_leases SET expires_at = NOW() - INTERVAL '5 seconds' WHERE lease_id = :lid"),
                    {"lid": winner},
                )
            assert (
                await store.acquire_runtime_lease(
                    "reclaimed",
                    provider_name="openai",
                    provider_max_concurrent=1,
                    agent_profile_id=ag.id,
                    agent_max_concurrent=1,
                    ceiling=1,
                    worker_id="w-new",
                    ttl_seconds=60,
                )
                is True
            )
            assert await store.release_runtime_lease("reclaimed", worker_id="w-new") is True
            # Release of unknown or wrong-owner lease returns False
            assert await store.release_runtime_lease(winner, worker_id="w-new") is False
        finally:
            await engine.dispose()

    asyncio.run(_exercise_pg())
