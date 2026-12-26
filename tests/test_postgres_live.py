"""Live PostgreSQL 16 integration tests for Alembic, SQLModel, Psycopg v3, locks, and staged artifacts."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import orjson
import pytest
from sqlalchemy import text
from typer.testing import CliRunner

from eidos_factory.cli import app
from eidos_factory.db import (
    LockRequest,
    PostgresFactoryStateStore,
    create_postgres_engine,
    listen_factory_events,
    run_downgrade,
    run_upgrade,
)
from eidos_factory.forge_broker import FileChange
from eidos_factory.workflows import (
    PostgresPatchArtifactStore,
    StagedPatchArtifact,
    compute_artifact_digest,
)

_TEST_DB_URL = os.environ.get("EIDOS_FACTORY_TEST_DATABASE_URL", "").strip()

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not _TEST_DB_URL,
        reason="Set EIDOS_FACTORY_TEST_DATABASE_URL to run live PostgreSQL 16 integration tests.",
    ),
]


def _reset_and_migrate(dsn: str) -> None:
    """Exercise upgrade -> downgrade 0003 -> downgrade 0002 -> upgrade head against live PostgreSQL 16."""
    run_upgrade("head", database_url=dsn)
    run_downgrade("0003", database_url=dsn)
    run_downgrade("0002", database_url=dsn)
    run_upgrade("head", database_url=dsn)


def test_live_postgres_migrations_and_register_repo_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise real Alembic migrations + eidos-factory db-upgrade & register-repo against PostgreSQL 16."""
    assert _TEST_DB_URL
    _reset_and_migrate(_TEST_DB_URL)

    factory_yaml = tmp_path / "factory.yaml"
    factory_yaml.write_text(
        """schemaVersion: "0.1"
name: live-pg-test
repositories:
  - forge: github
    owner: Acme
    name: Widgets
workerDefaults:
  harness: goose
  runner: k8s-gvisor-small
  model: claude-sonnet-4-6
x-eidos:
  baseRef: origin/main
  providers:
    anthropic:
      apiKeyEnv: ANTHROPIC_API_KEY
      maxConcurrentRuns: 4
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("DATABASE_URL", _TEST_DB_URL)
    runner = CliRunner()

    up_res = runner.invoke(app, ["db-upgrade"])
    assert up_res.exit_code == 0, up_res.output

    reg_1 = runner.invoke(app, ["register-repo", "--config", str(factory_yaml), "--json"])
    assert reg_1.exit_code == 0, reg_1.output
    data_1 = orjson.loads(reg_1.output)
    assert len(data_1["repositories"]) == 1
    assert data_1["repositories"][0]["slug"] == "acme/widgets"

    # Re-registering with different casing is idempotent and returns the same row ID.
    factory_yaml_upper = tmp_path / "factory_upper.yaml"
    factory_yaml_upper.write_text(
        factory_yaml.read_text(encoding="utf-8")
        .replace("owner: Acme", "owner: ACME")
        .replace("name: Widgets", "name: WIDGETS"),
        encoding="utf-8",
    )
    reg_2 = runner.invoke(app, ["register-repo", "--config", str(factory_yaml_upper), "--json"])
    assert reg_2.exit_code == 0, reg_2.output
    data_2 = orjson.loads(reg_2.output)
    assert data_2["repositories"][0]["id"] == data_1["repositories"][0]["id"]


def test_live_postgres_store_concurrency_locks_and_artifacts() -> None:
    """Verify real PostgreSQL 16 advisory locks, spec allocation, ticket lifecycle, and staged artifact integrity."""
    assert _TEST_DB_URL
    _reset_and_migrate(_TEST_DB_URL)

    async def _exercise() -> None:
        engine = create_postgres_engine(_TEST_DB_URL)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "TRUNCATE TABLE audit_events, staged_artifacts, worker_runs, wave_batches, "
                        "delta_locks, spec_allocations, tickets, repos RESTART IDENTITY CASCADE"
                    )
                )

            store = PostgresFactoryStateStore(engine)
            repo_a = await store.register_repo("OrgA/RepoA", "github", default_branch="main")
            repo_b = await store.register_repo("OrgB/RepoB", "gitlab", default_branch="main")
            assert repo_a.slug == "orga/repoa"
            found_a = await store.get_repo_by_forge_slug("github", "ORGA/REPOA")
            assert found_a is not None and found_a.id == repo_a.id

            # Concurrent atomic spec sequence allocation produces strictly contiguous unique integers.
            seqs = await asyncio.gather(*[store.allocate_spec_seq(repo_a.id, "DLT", 2026) for _ in range(12)])
            assert sorted(seqs) == list(range(1, 13))

            # advance_spec_seq atomically advances via GREATEST (both existing and fresh rows) and never moves backward.
            assert await store.advance_spec_seq(repo_a.id, "DLT", 2026, 50) == 50
            assert await store.advance_spec_seq(repo_a.id, "DLT", 2026, 10) == 50
            assert await store.allocate_spec_seq(repo_a.id, "DLT", 2026) == 51
            assert await store.advance_spec_seq(repo_b.id, "EXP", 2026, 15) == 15
            assert await store.allocate_spec_seq(repo_b.id, "EXP", 2026) == 16

            # Cross-repo ticket_id upsert returns the persisted owning repo_id (never silently overwrites).
            t1 = await store.upsert_ticket(
                101,
                repo_id=repo_a.id,
                title="Ticket 101",
                body="Body 101",
                mode="planned",
                state="planning",
            )
            assert t1.repo_id == repo_a.id
            t1_collision = await store.upsert_ticket(
                101,
                repo_id=repo_b.id,
                title="Hijack attempt",
                body="Should preserve owner",
                mode="planned",
                state="planning",
            )
            assert t1_collision.repo_id == repo_a.id

            t2 = await store.upsert_ticket(
                102,
                repo_id=repo_a.id,
                title="Ticket 102",
                body="Body 102",
                mode="planned",
                state="planning",
            )
            t3 = await store.upsert_ticket(
                103,
                repo_id=repo_a.id,
                title="Ticket 103",
                body="Body 103",
                mode="direct",
                state="building",
            )
            assert t2.id == 102 and t3.id == 103

            # Concurrent write lock acquisition on the same scope is serialized by pg_advisory_xact_lock.
            req_write = [LockRequest("entity_direct", "CMP-AUTH", "modify")]
            res_1, res_2 = await asyncio.gather(
                store.try_acquire_locks(repo_a.id, 101, req_write),
                store.try_acquire_locks(repo_a.id, 102, req_write),
            )
            assert sorted([res_1.acquired, res_2.acquired]) == [False, True]
            winner = 101 if res_1.acquired else 102
            loser = 102 if res_1.acquired else 101
            loser_res = res_2 if res_1.acquired else res_1
            assert winner in loser_res.conflicting_ticket_ids

            # Write-lock downgrade guard in SQL ON CONFLICT: requesting read_guard alone preserves held write lock.
            assert (
                await store.try_acquire_locks(
                    repo_a.id,
                    winner,
                    [LockRequest("entity_direct", "CMP-AUTH", "read_guard")],
                )
            ).acquired is True
            assert (
                await store.try_acquire_locks(
                    repo_a.id,
                    loser,
                    [LockRequest("entity_direct", "CMP-AUTH", "read_guard")],
                )
            ).acquired is False

            # Shared read_guard locks succeed concurrently across multiple tickets.
            read_a, read_b = await asyncio.gather(
                store.try_acquire_locks(
                    repo_a.id, 101, [LockRequest("entity_blast_radius", "DOM-SHARED", "read_guard")]
                ),
                store.try_acquire_locks(
                    repo_a.id, 102, [LockRequest("entity_blast_radius", "DOM-SHARED", "read_guard")]
                ),
            )
            assert read_a.acquired is True and read_b.acquired is True

            # Draft PR tracking, SHA-pinned lookup, approval, worker run, wave batch, and audit trail.
            sha = "a" * 40
            contract_hash = "b" * 64
            await store.record_draft_pr(
                winner,
                pr_number=77,
                branch_name="eidos/ticket-winner",
                draft_head_sha=sha,
                dlt_id="DLT-2026-001",
                approved_contract_hash=contract_hash,
                state="awaiting_spec_approval",
            )
            assert await store.find_waiting_ticket_by_pr(repo_a.id, 77, head_sha="f" * 40) is None
            waiting = await store.find_waiting_ticket_by_pr(repo_a.id, 77, head_sha=sha)
            assert waiting is not None
            waiting_ticket_id, waiting_contract_hash = waiting
            assert waiting_ticket_id == winner
            assert waiting_contract_hash == contract_hash

            await store.record_ticket_approval(
                winner,
                approved_contract_hash="b" * 64,
                approved_by="reviewer-alice",
            )
            run_id = await store.record_worker_run(
                ticket_id=winner,
                stage="build",
                provider="anthropic",
                model="claude-sonnet-4-6",
                harness="goose",
                exit_code=0,
                patch_sha256="c" * 64,
            )
            assert run_id >= 1
            batch_id = await store.record_wave_batch(
                repo_id=repo_a.id,
                wave_branch="eidos/wave-1",
                state="merged",
                ticket_ids=[winner],
            )
            assert batch_id >= 1
            await store.append_audit_event(
                ticket_id=winner,
                actor="system",
                event_type="live_pg_test",
                payload={"ok": True},
            )

            # Live PostgresPatchArtifactStore save, load, review approval, and tamper rejection.
            artifact_store = PostgresPatchArtifactStore(store)
            changes = (FileChange(path="src/demo.py", content="print('hi')\n"),)
            digest = compute_artifact_digest(
                patch_text="diff --git a/src/demo.py b/src/demo.py\n",
                file_changes=changes,
                repo_id=repo_a.id,
                ticket_id=winner,
                pr_number=77,
                branch="eidos/ticket-winner",
                base_head_sha=sha,
                spec_id="DLT-2026-001",
                delta_path="eidos/deltas/dlt-2026-001.md",
                spec_verified=True,
            )
            artifact = StagedPatchArtifact(
                patch_sha256=digest,
                patch_text="diff --git a/src/demo.py b/src/demo.py\n",
                file_changes=changes,
                repo_id=repo_a.id,
                ticket_id=winner,
                pr_number=77,
                branch="eidos/ticket-winner",
                base_head_sha=sha,
                spec_id="DLT-2026-001",
                delta_path="eidos/deltas/dlt-2026-001.md",
                spec_verified=True,
            )
            saved_digest = await artifact_store.asave(artifact)
            assert saved_digest == digest
            loaded = await artifact_store.aload(digest)
            assert loaded == artifact

            assert (
                await artifact_store.aload_review(
                    digest,
                    repo_id=repo_a.id,
                    ticket_id=winner,
                    spec_id="DLT-2026-001",
                    pr_number=77,
                )
                is False
            )
            await artifact_store.asave_review(
                digest,
                repo_id=repo_a.id,
                ticket_id=winner,
                spec_id="DLT-2026-001",
                pr_number=77,
                approved=True,
                reason="Looks solid",
            )
            assert (
                await artifact_store.aload_review(
                    digest,
                    repo_id=repo_a.id,
                    ticket_id=winner,
                    spec_id="DLT-2026-001",
                    pr_number=77,
                )
                is True
            )

            # Tampering with stored JSON payload fails closed on aload().
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "UPDATE staged_artifacts "
                        "SET payload = jsonb_set(payload, '{patch_text}', '\"tampered\"'::jsonb) "
                        "WHERE patch_sha256 = :sha"
                    ),
                    {"sha": digest},
                )
            with pytest.raises(ValueError, match="integrity check failed"):
                await artifact_store.aload(digest)

            # PR merge transitions ticket to merged and releases all locks for that ticket.
            closed_ids = await store.record_ticket_pr_closed(repo_a.id, 77, merged=True)
            assert closed_ids == [winner]
            # Now loser can acquire CMP-AUTH write lock cleanly!
            retry = await store.try_acquire_locks(repo_a.id, loser, req_write)
            assert retry.acquired is True
            released = await store.release_locks(repo_a.id, loser)
            assert released >= 1
        finally:
            await engine.dispose()

    asyncio.run(_exercise())


def test_live_postgres_circuit_breaker_and_listen_notify() -> None:
    """Verify migration 0004 circuit_breaker_state persistence and real PostgreSQL LISTEN/NOTIFY fan-out."""
    assert _TEST_DB_URL
    _reset_and_migrate(_TEST_DB_URL)

    async def _exercise() -> None:
        engine_a = create_postgres_engine(_TEST_DB_URL)
        engine_b = create_postgres_engine(_TEST_DB_URL)
        stop_event = asyncio.Event()
        received: list[dict[str, object]] = []
        listener_ready = asyncio.Event()

        async def _consume() -> None:
            async def _run_stream() -> None:
                async for event in listen_factory_events(
                    _TEST_DB_URL,
                    stop_event=stop_event,
                    poll_timeout_seconds=0.2,
                ):
                    received.append(event)
                    if len(received) >= 3:
                        stop_event.set()
                        break

            # Signal readiness shortly after opening connection; LISTEN runs before notifications.
            task = asyncio.create_task(_run_stream())
            await asyncio.sleep(0.35)
            listener_ready.set()
            await task

        try:
            async with engine_a.begin() as conn:
                await conn.execute(
                    text(
                        "TRUNCATE TABLE circuit_breaker_state, audit_events, staged_artifacts, "
                        "worker_runs, wave_batches, delta_locks, spec_allocations, tickets, repos "
                        "RESTART IDENTITY CASCADE"
                    )
                )

            store_a = PostgresFactoryStateStore(engine_a)
            store_b = PostgresFactoryStateStore(engine_b)
            repo = await store_a.register_repo("OrgLive/NotifyRepo", "github", default_branch="main")
            assert await store_a.is_dispatch_allowed() is True
            assert await store_b.is_dispatch_allowed() is True

            consumer_task = asyncio.create_task(_consume())
            await asyncio.wait_for(listener_ready.wait(), timeout=5.0)

            tripped = await store_a.set_circuit_breaker(
                state="open",
                manual_override=True,
                failure_rate=0.45,
                reason="Live Postgres breaker trip",
                updated_by="ops@live",
            )
            assert tripped.state == "open"
            assert tripped.manual_override is True
            assert await store_b.is_dispatch_allowed() is False
            reloaded = await store_b.get_circuit_breaker()
            assert reloaded.state == "open"
            assert reloaded.manual_override is True
            assert reloaded.reason == "Live Postgres breaker trip"
            assert reloaded.updated_by == "ops@live"

            batch_id = await store_a.record_wave_batch(
                repo_id=repo.id,
                wave_branch="eidos/wave-live",
                state="testing",
                ticket_ids=[],
            )
            await store_b.update_wave_batch(batch_id, state="merged", ticket_ids=[], merged=True)
            await store_b.set_circuit_breaker(
                state="closed",
                manual_override=False,
                failure_rate=0.0,
                reason="Operator reset",
                updated_by="ops@live",
            )
            assert await store_a.is_dispatch_allowed() is True

            await asyncio.wait_for(consumer_task, timeout=10.0)
            event_names = [str(ev.get("event", "")) for ev in received]
            assert "circuit_breaker_changed" in event_names
            assert "wave_updated" in event_names
        finally:
            stop_event.set()
            await engine_a.dispose()
            await engine_b.dispose()

    asyncio.run(_exercise())
