"""Pipeline tests covering incremental seeding, eidos sync, SQLite backup, atomic commit, pruning, and orphan GC."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import importlib.util
import os
import sqlite3
import stat
import subprocess
import sys
import textwrap
import threading
from collections.abc import Generator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import orjson
import pytest
from compression import zstd

from factory_core.db.types import POLLER_LEADER_LOCK_KEY, SnapshotCreate
from factory_core.storage import FilesystemSnapshotStore, StorageError, StoredObjectMeta, validate_portal_prefix
from worker_indexer.services.builder import (
    ORPHAN_GC_LEADER_LOCK_KEY,
    IncrementalSnapshotBuilder,
    OrphanGarbageCollector,
    SnapshotBuildError,
    export_clean_sqlite_backup,
)
from worker_indexer.services.mirror_cache import CheckedOutWorktree, MirrorCache
from worker_indexer.services.worker import IndexerWorker

if TYPE_CHECKING:
    from fakes import InMemoryWorkerIndexerRepository


def _new_fake_store(*, clock: Any = None) -> InMemoryWorkerIndexerRepository:
    mod = sys.modules.get("worker_indexer_test_fakes")
    if mod is None:
        spec = importlib.util.spec_from_file_location("worker_indexer_test_fakes", Path(__file__).with_name("fakes.py"))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["worker_indexer_test_fakes"] = mod
        spec.loader.exec_module(mod)
    cls = cast("type[InMemoryWorkerIndexerRepository]", mod.InMemoryWorkerIndexerRepository)
    return cls() if clock is None else cls(clock=clock)


def _run_git(args: list[str], *, cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test Author",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test Author",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _create_bare_origin_with_commits(root: Path, name: str, count: int = 3) -> tuple[Path, list[str]]:
    origin = root / f"{name}.git"
    work = root / f"{name}-src"
    origin.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    _run_git(["init", "--bare", "--initial-branch=main", str(origin)], cwd=root)
    _run_git(["init", "--initial-branch=main", str(work)], cwd=root)
    _run_git(["remote", "add", "origin", str(origin)], cwd=work)

    shas: list[str] = []
    (work / "eidos").mkdir(parents=True, exist_ok=True)
    for idx in range(1, count + 1):
        (work / "eidos" / "system.md").write_text(f"# System v{idx}\n", encoding="utf-8")
        (work / "app.py").write_text(f"VERSION = {idx}\n", encoding="utf-8")
        _run_git(["add", "."], cwd=work)
        _run_git(["commit", "-m", f"commit {idx}"], cwd=work)
        shas.append(_run_git(["rev-parse", "HEAD"], cwd=work))
    _run_git(["push", "-u", "origin", "main"], cwd=work)
    return origin, shas


def _write_fake_eidos_cli(path: Path, log_file: Path, mode_file: Path) -> Path:
    """Create a real executable Python script emulating `eidos index sync` and `eidos index semantic sync`."""
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import os
        import sqlite3
        import sys
        from pathlib import Path

        import orjson

        args = sys.argv[1:]
        cwd = Path.cwd()
        log_path = Path({str(log_file)!r})
        mode_path = Path({str(mode_file)!r})
        mode = mode_path.read_text(encoding="utf-8").strip() if mode_path.exists() else "ok"

        db_path = cwd / "eidos" / ".cache" / "index.db"
        prior_seed_marker = None
        if db_path.is_file():
            try:
                conn = sqlite3.connect(str(db_path))
                row = conn.execute("SELECT value FROM metadata WHERE key = 'build_seq';").fetchone()
                if row:
                    prior_seed_marker = row[0]
                conn.close()
            except Exception as exc:
                prior_seed_marker = f"err:{{exc}}"

        entry = {{
            "args": args,
            "cwd": str(cwd),
            "prior_seed_marker": prior_seed_marker,
            "HF_HUB_OFFLINE": os.environ.get("HF_HUB_OFFLINE"),
            "EIDOS_NO_UPDATE_CHECK": os.environ.get("EIDOS_NO_UPDATE_CHECK"),
            "EIDOS_SEMANTIC_REMOTE_EMBED_URL": os.environ.get("EIDOS_SEMANTIC_REMOTE_EMBED_URL"),
            "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": os.environ.get("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS"),
            "EIDOS_INDEX_REMOTE_TOKEN": os.environ.get("EIDOS_INDEX_REMOTE_TOKEN"),
            "DATABASE_URL": os.environ.get("DATABASE_URL"),
            "S3_SECRET_ACCESS_KEY": os.environ.get("S3_SECRET_ACCESS_KEY"),
            "GITHUB_TOKEN": os.environ.get("GITHUB_TOKEN"),
        }}
        with log_path.open("ab") as fh:
            fh.write(orjson.dumps(entry) + b"\\n")

        if args[:2] == ["index", "sync"]:
            if mode == "sync_fail":
                sys.stderr.write("fatal parse error in eidos specs\\n")
                sys.exit(2)
            if mode == "sync_no_db":
                print(orjson.dumps({{"status": "ok"}}).decode("utf-8"))
                sys.exit(0)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_path))
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);")
            conn.execute("CREATE TABLE IF NOT EXISTS spec_embeddings (id TEXT PRIMARY KEY, vec BLOB);")
            content = (cwd / "eidos" / "system.md").read_text(encoding="utf-8").strip()
            conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.1');")
            conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('build_seq', ?);", (content,))
            if prior_seed_marker is not None:
                conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('seeded_from', ?);", (str(prior_seed_marker),))
            conn.commit()
            conn.close()
            print(orjson.dumps({{"status": "ok", "seeded": prior_seed_marker is not None}}).decode("utf-8"))
            sys.exit(0)

        if args[:3] == ["index", "semantic", "sync"]:
            if mode == "semantic_fail":
                tok = os.environ.get("EIDOS_INDEX_REMOTE_TOKEN", "")
                sys.stderr.write(f"embed upstream 503 with token {{tok}}\\n")
                sys.exit(1)
            if mode == "semantic_warn_json":
                print(orjson.dumps({{"status": "skipped", "warning": "remote embed flag unsupported"}}).decode("utf-8"))
                sys.exit(0)
            if mode == "semantic_sleep":
                import time
                time.sleep(5.0)
                sys.exit(0)
            conn = sqlite3.connect(str(db_path))
            conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', 'harrier-v1');")
            conn.execute("INSERT OR REPLACE INTO spec_embeddings (id, vec) VALUES ('SYS-1', X'01020304');")
            conn.commit()
            conn.close()
            print(orjson.dumps({{"status": "ok", "embedded": 1}}).decode("utf-8"))
            sys.exit(0)

        sys.stderr.write(f"unexpected args: {{args}}\\n")
        sys.exit(1)
        """
    )
    path.write_text(script, encoding="utf-8")
    os.chmod(path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    return path


def _read_cli_log(log_file: Path) -> list[dict[str, object]]:
    if not log_file.is_file():
        return []
    return [orjson.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.invariant
def test_incremental_seed_build_upload_atomic_commit_and_gc(tmp_path: Path) -> None:
    """INV-INDEXER-INCREMENTAL-ATOMIC-PUBLISH: verify incremental seeding (incl. ZstdError fail-open),
    offline eidos sync + remote semantic sync fail-open, SQLite backup(), content-addressed S3 upload,
    fenced atomic PG commit with monotonic update_latest, per-job prune, and leader-locked orphan GC.
    """

    async def _run() -> None:
        origin, shas = _create_bare_origin_with_commits(tmp_path / "origins", "alpha", count=3)
        commit_1, commit_2, commit_3 = shas
        log_file = tmp_path / "eidos-cli.log"
        mode_file = tmp_path / "eidos-mode.txt"
        fake_eidos = _write_fake_eidos_cli(tmp_path / "fake-eidos", log_file, mode_file)

        now_holder = [datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)]
        state_store = _new_fake_store(clock=lambda: now_holder[0])
        await state_store.update_server_settings(enable_embeddings=True, default_max_snapshots=2)
        snapshot_store = FilesystemSnapshotStore(tmp_path / "s3-bucket")

        repo = await state_store.create_repo(
            forge="bare_git",
            slug="acme/alpha",
            default_branch="main",
            clone_url=str(origin),
            max_snapshots=2,
        )

        secret_env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path),
            "DATABASE_URL": "postgresql://leaked:pw@db/eidos",
            "S3_SECRET_ACCESS_KEY": "super-secret-s3-value",
            "GITHUB_TOKEN": "should-not-leak-to-eidos",
        }
        embed_token = "internal-embed-bearer-xyz987"
        mirror_cache = MirrorCache(
            tmp_path / "work",
            max_mirror_disk_mb=64,
            host_env=secret_env,
            allow_local_paths=True,
        )
        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
            eidos_binary=str(fake_eidos),
            embed_service_url="http://svc-embed:8082",
            embed_internal_token=embed_token,
            host_env=secret_env,
        )
        worker = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            worker_id="worker-inv-1",
            lease_seconds=300,
        )

        # 1. Cold build for commit_1 (default branch HEAD is commit_3, so pin commit_1 first via a separate repo state,
        # or test commit_1 as pinned? Better: move origin main to commit_1 first so commit_1 IS default HEAD!)
        _run_git(["update-ref", "refs/heads/main", commit_1], cwd=origin)
        await state_store.enqueue_job(repo.id, trigger_source="poll")
        out1 = await worker.claim_and_process_one()
        assert out1 is not None and out1.status == "succeeded" and out1.snapshot is not None
        snap1 = out1.snapshot
        assert snap1.commit_sha == commit_1
        assert snap1.is_latest is True
        assert snap1.schema_version == "2.1"
        assert snap1.embedding_schema_version == "harrier-v1"
        assert snap1.has_embeddings is True
        assert snap1.embedding_warning is None
        assert snap1.zstd_object_key.startswith(f"snapshots/acme__alpha--{repo.id}/{commit_1}/2.1_harrier-v1/")
        assert snap1.zstd_object_key.endswith("/index.db.zst")
        assert snap1.gzip_object_key.endswith("/index.db.gz")
        # Ephemeral worktree cleaned up in finally:
        assert list(mirror_cache.worktrees_dir.iterdir()) == []

        # Verify uploaded .zst and .gz wire SHA-256 + clean DELETE-journal SQLite backup()
        zst_dest = tmp_path / "dl1.zst"
        gz_dest = tmp_path / "dl1.gz"
        await snapshot_store.get_object_to_file(snap1.zstd_object_key, zst_dest)
        await snapshot_store.get_object_to_file(snap1.gzip_object_key, gz_dest)
        zst_bytes = zst_dest.read_bytes()
        gz_bytes = gz_dest.read_bytes()
        assert hashlib.sha256(zst_bytes).hexdigest() == snap1.zstd_sha256
        assert hashlib.sha256(gz_bytes).hexdigest() == snap1.gzip_sha256
        raw_from_zst = zstd.decompress(zst_bytes)
        raw_from_gz = gzip.decompress(gz_bytes)
        assert raw_from_zst == raw_from_gz
        assert hashlib.sha256(raw_from_zst).hexdigest() == snap1.uncompressed_sha256
        assert len(raw_from_zst) == snap1.uncompressed_bytes

        # Confirm clean SQLite backup exported journal_mode = delete (not wal)
        check_db = tmp_path / "check1.db"
        check_db.write_bytes(raw_from_zst)
        conn = sqlite3.connect(str(check_db))
        jmode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        conn.close()
        assert str(jmode).lower() == "delete"

        # Verify env isolation + offline flags + remote embed env passed to fake eidos CLI
        calls = _read_cli_log(log_file)
        assert len(calls) == 2
        sync_call, sem_call = calls
        assert sync_call["args"] == ["index", "sync", "--no-semantic", "--json"]
        assert sync_call["prior_seed_marker"] is None
        assert sync_call["HF_HUB_OFFLINE"] == "1"
        assert sync_call["EIDOS_NO_UPDATE_CHECK"] == "1"
        assert sync_call["DATABASE_URL"] is None
        assert sync_call["S3_SECRET_ACCESS_KEY"] is None
        assert sync_call["GITHUB_TOKEN"] is None
        assert sync_call["EIDOS_INDEX_REMOTE_TOKEN"] is None

        assert sem_call["args"] == ["index", "semantic", "sync", "--json"]
        assert sem_call["HF_HUB_OFFLINE"] == "1"
        assert sem_call["EIDOS_NO_UPDATE_CHECK"] == "1"
        assert sem_call["EIDOS_SEMANTIC_REMOTE_EMBED_URL"] == "http://svc-embed:8082/v1/embed"
        assert sem_call["EIDOS_SEMANTIC_REMOTE_EMBED_DOCS"] == "true"
        assert sem_call["EIDOS_INDEX_REMOTE_TOKEN"] == embed_token

        # 2. Advance origin main to commit_2 -> incremental seed hit from snap1!
        now_holder[0] += timedelta(seconds=60)
        _run_git(["update-ref", "refs/heads/main", commit_2], cwd=origin)
        await state_store.enqueue_job(repo.id, trigger_source="webhook")
        out2 = await worker.claim_and_process_one()
        assert out2 is not None and out2.status == "succeeded" and out2.snapshot is not None
        snap2 = out2.snapshot
        assert snap2.commit_sha == commit_2
        assert snap2.is_latest is True
        latest_after_2 = await state_store.get_latest_snapshot(repo.id)
        assert latest_after_2 is not None and latest_after_2.id == snap2.id

        calls = _read_cli_log(log_file)
        assert calls[2]["prior_seed_marker"] == "# System v1"

        # 3. Pinned historical rebuild of commit_1 -> update_latest=False preserves snap2 as is_latest!
        now_holder[0] += timedelta(seconds=60)
        mode_file.write_text("semantic_fail", encoding="utf-8")
        await state_store.enqueue_job(repo.id, requested_sha=commit_1, trigger_source="admin")
        out_hist = await worker.claim_and_process_one()
        assert out_hist is not None and out_hist.status == "succeeded" and out_hist.snapshot is not None
        snap_hist = out_hist.snapshot
        assert snap_hist.commit_sha == commit_1
        assert snap_hist.is_latest is False
        # Remote semantic sync failed open AND redacted EMBED_INTERNAL_TOKEN!
        assert snap_hist.embedding_warning is not None
        assert "[REDACTED]" in snap_hist.embedding_warning
        assert embed_token not in snap_hist.embedding_warning
        latest_still_2 = await state_store.get_latest_snapshot(repo.id)
        assert latest_still_2 is not None and latest_still_2.commit_sha == commit_2

        # 4. Corrupt the latest snapshot zstd blob in SnapshotStore -> explicit ZstdError fail-open to cold build!
        # Also keep semantic_fail on this cold build to verify has_embeddings=False + redacted warning on cold failure.
        await snapshot_store.put_object_bytes(snap2.zstd_object_key, b"corrupt-zstd-payload-not-a-frame")
        mode_file.write_text("semantic_fail", encoding="utf-8")
        now_holder[0] += timedelta(seconds=60)
        _run_git(["update-ref", "refs/heads/main", commit_3], cwd=origin)
        await state_store.enqueue_job(repo.id, trigger_source="poll")
        out3 = await worker.claim_and_process_one()
        assert out3 is not None and out3.status == "succeeded" and out3.snapshot is not None
        snap3 = out3.snapshot
        assert snap3.commit_sha == commit_3
        assert snap3.is_latest is True
        assert snap3.has_embeddings is False
        assert snap3.embedding_warning is not None and "[REDACTED]" in snap3.embedding_warning
        # Because max_snapshots=2, older snapshot DB rows were pruned while S3 objects remain intact during the
        # grace window (M11: avoiding 0s-grace race against 300s presigned URLs) until OrphanGarbageCollector sweeps them!
        assert len(out3.pruned_keys) >= 2
        for pruned_key in out3.pruned_keys:
            assert await snapshot_store.head_object(pruned_key) is not None
        # Retained snapshots remain intact in SnapshotStore
        assert await snapshot_store.head_object(snap3.zstd_object_key) is not None
        assert await snapshot_store.head_object(snap3.gzip_object_key) is not None

        # Verify corrupt seed fell back to cold build (prior_seed_marker is None)
        calls = _read_cli_log(log_file)
        assert calls[-2]["prior_seed_marker"] is None

        # 5. Leader-locked grace-aged OrphanGarbageCollector (M9: dedicated ORPHAN_GC_LEADER_LOCK_KEY)
        assert ORPHAN_GC_LEADER_LOCK_KEY != POLLER_LEADER_LOCK_KEY
        assert ORPHAN_GC_LEADER_LOCK_KEY < 0
        orphan_old_key = "snapshots/repo-999/deadbeef/2.1_none/0123456789abcdef/index.db.zst"
        orphan_recent_key = "snapshots/repo-999/cafebabe/2.1_none/fedcba9876543210/index.db.zst"
        model_key = "models/harrier-oss/model.onnx"
        await snapshot_store.put_object_bytes(orphan_old_key, b"old-orphan")
        await snapshot_store.put_object_bytes(orphan_recent_key, b"recent-orphan")
        await snapshot_store.put_object_bytes(model_key, b"model-weights")

        # Backdate orphan_old_key + previously DB-pruned keys past max(3600, 2 * lease_seconds=600) = 3600s
        old_ts = (now_holder[0] - timedelta(seconds=3700)).timestamp()
        recent_ts = (now_holder[0] - timedelta(seconds=120)).timestamp()
        os.utime(snapshot_store.root_dir / orphan_old_key, (old_ts, old_ts))
        for pruned_key in out3.pruned_keys:
            os.utime(snapshot_store.root_dir / pruned_key, (old_ts, old_ts))
        os.utime(snapshot_store.root_dir / orphan_recent_key, (recent_ts, recent_ts))
        os.utime(snapshot_store.root_dir / model_key, (old_ts, old_ts))

        # Requesting dangerously tiny orphan_min_age_seconds=10 MUST be clamped to max(3600, 2*lease_seconds)
        gc = OrphanGarbageCollector(
            state_store=state_store,
            snapshot_store=snapshot_store,
            lease_seconds=2000,
            orphan_min_age_seconds=10,
            clock=lambda: now_holder[0],
        )
        assert gc.effective_min_age_seconds == 4000

        # With lease_seconds=300, safety floor is 3600s
        gc = OrphanGarbageCollector(
            state_store=state_store,
            snapshot_store=snapshot_store,
            lease_seconds=300,
            orphan_min_age_seconds=10,
            clock=lambda: now_holder[0],
        )
        assert gc.effective_min_age_seconds == 3600
        assert gc.leader_lock_key == ORPHAN_GC_LEADER_LOCK_KEY

        # Holding ORPHAN_GC_LEADER_LOCK_KEY skips GC cleanly; holding POLLER_LEADER_LOCK_KEY does NOT block GC!
        async with state_store.leader_lock(ORPHAN_GC_LEADER_LOCK_KEY) as held:
            assert held is True
            skipped = await gc.run_once()
            assert skipped.acquired_lock is False
            assert skipped.deleted == 0
            assert await snapshot_store.head_object(orphan_old_key) is not None

        # Even while POLLER_LEADER_LOCK_KEY is held, GC acquires its own lock and deletes aged unreferenced objects!
        async with state_store.leader_lock(POLLER_LEADER_LOCK_KEY) as poller_held:
            assert poller_held is True
            res = await gc.run_once()
        assert res.acquired_lock is True
        assert res.deleted == 1 + len(out3.pruned_keys)
        assert res.skipped_recent >= 1
        assert res.skipped_referenced >= 2
        assert await snapshot_store.head_object(orphan_old_key) is None
        for pruned_key in out3.pruned_keys:
            assert await snapshot_store.head_object(pruned_key) is None
        assert await snapshot_store.head_object(orphan_recent_key) is not None
        assert await snapshot_store.head_object(model_key) is not None
        assert await snapshot_store.head_object(snap3.zstd_object_key) is not None

    asyncio.run(_run())
    # 6. Multi-branch prior-snapshot seeding fallback (branch latest -> default_branch latest)
    _assert_seed_from_latest_snapshot_branch_fallback(tmp_path / "branch-seed")


def test_builder_edge_cases_missing_seed_non_sqlite_and_failures(tmp_path: Path) -> None:
    """Verify missing seed fallback, valid-zstd non-SQLite fallback, semantic JSON warning/timeout, and sync failures."""

    async def _run() -> None:
        origin, _shas = _create_bare_origin_with_commits(tmp_path / "origins", "beta", count=1)
        log_file = tmp_path / "eidos-cli.log"
        mode_file = tmp_path / "eidos-mode.txt"
        fake_eidos = _write_fake_eidos_cli(tmp_path / "fake-eidos", log_file, mode_file)

        state_store = _new_fake_store()
        await state_store.update_server_settings(enable_embeddings=True)
        snapshot_store = FilesystemSnapshotStore(tmp_path / "bucket")
        repo = await state_store.create_repo(
            forge="bare_git",
            slug="acme/beta",
            default_branch="main",
            clone_url=str(origin),
        )
        mirror_cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
            eidos_binary=str(fake_eidos),
            embed_service_url="http://svc-embed:8082/v1/embed",
            embed_internal_token="test-embed-token",
            semantic_timeout_seconds=1,
        )

        # L-WORKER-6: unset EMBED_INTERNAL_TOKEN skips spawning `eidos index semantic sync` and records warning
        no_tok_builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
            eidos_binary=str(fake_eidos),
            embed_service_url="http://svc-embed:8082",
            embed_internal_token=None,
        )
        res_notok = await no_tok_builder.build_and_publish(repo)
        assert res_notok.embedding_warning is not None
        assert "EMBED_INTERNAL_TOKEN" in res_notok.embedding_warning
        assert not any(
            isinstance(entry.get("args"), list)
            and cast(list[object], entry["args"])[:3] == ["index", "semantic", "sync"]
            for entry in _read_cli_log(log_file)
        )
        await snapshot_store.delete_object(res_notok.snapshot.zstd_object_key)
        await state_store.prune_branch_snapshots(repo.id, branches=["main"])

        # Seeded build with JSON warning from semantic sync
        mode_file.write_text("semantic_warn_json", encoding="utf-8")
        res1 = await builder.build_and_publish(repo)
        assert res1.seed_outcome == "miss"
        assert res1.embedding_warning == "remote embed flag unsupported"

        # Delete object behind latest snapshot -> missing seed fails open with seed_outcome='miss'
        await snapshot_store.delete_object(res1.snapshot.zstd_object_key)
        mode_file.write_text("ok", encoding="utf-8")
        res2 = await builder.build_and_publish(repo)
        assert res2.seed_outcome == "miss"

        # Overwrite with valid zstd frame containing non-SQLite bytes -> caught and falls back to cold build
        await snapshot_store.put_object_bytes(res2.snapshot.zstd_object_key, zstd.compress(b"NOT_A_SQLITE_FILE_HEADER"))
        mode_file.write_text("semantic_sleep", encoding="utf-8")
        res3 = await builder.build_and_publish(repo)
        assert res3.seed_outcome == "corrupt"
        assert res3.embedding_warning is not None

        # Sync non-zero exit raises SnapshotBuildError and cleans up worktree
        mode_file.write_text("sync_fail", encoding="utf-8")
        with pytest.raises(SnapshotBuildError, match="eidos index sync failed"):
            await builder.build_and_publish(repo)
        assert list(mirror_cache.worktrees_dir.iterdir()) == []

        # Sync succeeding on a cold repo without producing index.db raises SnapshotBuildError
        cold_repo = await state_store.create_repo(
            forge="bare_git",
            slug="acme/beta-cold",
            default_branch="main",
            clone_url=str(origin),
        )
        mode_file.write_text("sync_no_db", encoding="utf-8")
        with pytest.raises(SnapshotBuildError, match="was not created"):
            await builder.build_and_publish(cold_repo)
        assert list(mirror_cache.worktrees_dir.iterdir()) == []

        # Missing binary raises SnapshotBuildError
        bad_builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
            eidos_binary=str(tmp_path / "does-not-exist-eidos"),
        )
        with pytest.raises(SnapshotBuildError, match="Failed to launch eidos CLI"):
            await bad_builder.build_and_publish(repo)

    asyncio.run(_run())


def test_export_clean_sqlite_backup_and_orphan_gc_error_handling(tmp_path: Path) -> None:
    """Verify export_clean_sqlite_backup error cases and OrphanGarbageCollector resilience."""
    with pytest.raises(SnapshotBuildError, match="was not created"):
        export_clean_sqlite_backup(tmp_path / "missing.db", tmp_path / "out.db")

    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"not sqlite at all")
    with pytest.raises(SnapshotBuildError, match="SQLite backup/metadata inspection failed"):
        export_clean_sqlite_backup(corrupt_db, tmp_path / "out2.db")

    class _FlakyStore(FilesystemSnapshotStore):
        async def list_objects(self, prefix: str = "") -> list[StoredObjectMeta]:
            del prefix
            return [
                StoredObjectMeta(key="snapshots/no-mtime.zst", size_bytes=10, last_modified=None),
                StoredObjectMeta(
                    key="snapshots/err-delete.zst",
                    size_bytes=10,
                    last_modified=datetime(2020, 1, 1, tzinfo=UTC),
                ),
            ]

        async def delete_object(self, key: str) -> bool:
            raise StorageError(f"boom deleting {key}")

    async def _run_gc() -> None:
        state_store = _new_fake_store()
        gc = OrphanGarbageCollector(
            state_store=state_store,
            snapshot_store=_FlakyStore(tmp_path / "flaky"),
            lease_seconds=300,
            clock=lambda: datetime(2026, 12, 30, tzinfo=UTC),
        )
        res = await gc.run_once()
        assert res.acquired_lock is True
        assert res.scanned == 2
        assert res.skipped_recent == 1
        assert res.errors == 1
        assert res.deleted == 0

    asyncio.run(_run_gc())


def test_cancel_during_worktree_enter_offloads_cleanup_off_event_loop(tmp_path: Path) -> None:
    """Regression test for #27 #6: cancelling build_artifacts during acquire_worktree.__enter__
    must offload __exit__ cleanup via asyncio.create_task(asyncio.to_thread(...)) with a retained
    strong task reference so blocking git worktree teardown never stalls the event loop.
    """

    async def _run() -> None:
        loop_thread_id = threading.get_ident()
        enter_started = threading.Event()
        allow_enter_finish = threading.Event()
        exit_started = threading.Event()
        allow_exit_finish = threading.Event()
        exit_thread_ids: list[int] = []

        state_store = _new_fake_store()
        snapshot_store = FilesystemSnapshotStore(tmp_path / "bucket")
        mirror_cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        repo = await state_store.create_repo(forge="github", slug="acme/cancel-enter")

        @contextlib.contextmanager
        def _slow_acquire_worktree(
            repo: object,
            *,
            requested_sha: str | None = None,
            branch: str | None = None,
            history_depth: int = 500,
            credential_profile: object = None,
            job_id: int | str | None = None,
        ) -> Generator[CheckedOutWorktree]:
            del repo, requested_sha, branch, history_depth, credential_profile, job_id
            enter_started.set()
            assert allow_enter_finish.wait(timeout=5.0)
            try:
                yield CheckedOutWorktree(
                    repo_id=1,
                    mirror_path=tmp_path / "mirror.git",
                    worktree_path=tmp_path / "wt",
                    commit_sha="a" * 40,
                    branch="main",
                    is_default_head=True,
                )
            finally:
                exit_thread_ids.append(threading.get_ident())
                exit_started.set()
                assert allow_exit_finish.wait(timeout=5.0)

        mirror_cache.acquire_worktree = _slow_acquire_worktree  # type: ignore[method-assign]
        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
        )

        export_dir = tmp_path / "export"
        export_dir.mkdir(parents=True, exist_ok=True)
        build_task = asyncio.create_task(builder.build_artifacts(repo, export_dir=export_dir))

        # Wait until acquire_worktree.__enter__ is actively running in a worker thread, then cancel build_task.
        await asyncio.to_thread(enter_started.wait, 5.0)
        assert enter_started.is_set()
        build_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await build_task

        # Unblock __enter__; done callback schedules __exit__ onto a worker thread (NOT the event loop thread).
        allow_enter_finish.set()
        await asyncio.to_thread(exit_started.wait, 5.0)
        assert exit_started.is_set()
        assert len(exit_thread_ids) == 1
        assert exit_thread_ids[0] != loop_thread_id
        # Strong task reference is retained while cleanup is running, and event loop remains responsive!
        assert len(builder._background_cleanup_tasks) == 1
        await asyncio.wait_for(asyncio.sleep(0.01), timeout=0.5)

        # Let __exit__ finish and verify strong reference is cleaned up via drain_background_cleanups().
        allow_exit_finish.set()
        await builder.drain_background_cleanups()
        assert len(builder._background_cleanup_tasks) == 0

    asyncio.run(_run())


@pytest.mark.invariant
def test_portal_build_upload_fail_open_prune_and_gc(tmp_path: Path) -> None:
    """INV-INDEXER-PORTAL-BUILD-AND-GC: fail-open portal build, symlink/traversal rejection, assets-before-index upload order, pruning, and orphan GC."""

    def _write_fake_portal_eidos(path: Path, mode_file: Path) -> Path:
        script = textwrap.dedent(
            f"""\
            #!{sys.executable}
            import os
            import sqlite3
            import sys
            from pathlib import Path

            import orjson

            args = sys.argv[1:]
            cwd = Path.cwd()
            mode_path = Path({str(mode_file)!r})
            mode = mode_path.read_text(encoding="utf-8").strip() if mode_path.exists() else "ok"

            if args[:2] == ["index", "sync"]:
                db_path = cwd / "eidos" / ".cache" / "index.db"
                db_path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(str(db_path))
                conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);")
                conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.1');")
                conn.commit()
                conn.close()
                print(orjson.dumps({{"status": "ok"}}).decode("utf-8"))
                sys.exit(0)

            if args[:2] == ["portal", "build"]:
                assert "--no-single-file" in args, f"Expected --no-single-file in portal build args: {{args}}"
                out_idx = args.index("-o") + 1
                out_dir = Path(args[out_idx])
                if mode == "portal_timeout":
                    import time
                    time.sleep(5)
                    sys.exit(0)
                if mode == "portal_fail":
                    tok = os.environ.get("EIDOS_INDEX_REMOTE_TOKEN", "")
                    sys.stderr.write(f"portal crash leak={{tok}}\\n")
                    sys.exit(3)
                out_dir.mkdir(parents=True, exist_ok=True)
                if mode == "portal_missing_index":
                    (out_dir / "data.json").write_text("{{}}", encoding="utf-8")
                    sys.exit(0)
                if mode == "portal_symlink_file":
                    (out_dir / "index.html").write_text("<html></html>", encoding="utf-8")
                    secret = cwd / "eidos" / "system.md"
                    os.symlink(secret, out_dir / "leak.txt")
                    sys.exit(0)
                if mode == "portal_symlink_dir":
                    (out_dir / "index.html").write_text("<html></html>", encoding="utf-8")
                    os.symlink(cwd, out_dir / "escape")
                    sys.exit(0)
                if mode == "portal_v2":
                    (out_dir / "assets").mkdir(parents=True, exist_ok=True)
                    (out_dir / "assets" / "portal-a09faa7e733a.js").write_text("console.log('v2');", encoding="utf-8")
                    (out_dir / "index.html").write_text("<html>Portal v2</html>", encoding="utf-8")
                    sys.exit(0)
                (out_dir / "assets").mkdir(parents=True, exist_ok=True)
                (out_dir / "assets" / "portal-a09faa7e733a.js").write_text("console.log('ok');", encoding="utf-8")
                (out_dir / "assets" / "portal-f1417114220e.css").write_text("body{{}}", encoding="utf-8")
                (out_dir / "assets" / "ignored.map").write_text("{{}}", encoding="utf-8")
                (out_dir / "data.json").write_text("{{}}", encoding="utf-8")
                (out_dir / "index.html").write_text("<html>Portal</html>", encoding="utf-8")
                sys.exit(0)

            sys.exit(1)
            """
        )
        path.write_text(script, encoding="utf-8")
        os.chmod(path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        return path

    async def _run() -> None:
        origin, shas = _create_bare_origin_with_commits(tmp_path / "origins", "portal-repo", count=2)
        sha_1, sha_2 = shas
        mode_file = tmp_path / "mode.txt"
        fake_eidos = _write_fake_portal_eidos(tmp_path / "fake-portal-eidos", mode_file)
        now_holder = [datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)]
        state_store = _new_fake_store(clock=lambda: now_holder[0])
        await state_store.update_server_settings(enable_embeddings=False, portal_enabled=False, default_max_snapshots=1)
        upload_order: list[str] = []
        fail_portal_upload = [False]

        class _RecordingStore(FilesystemSnapshotStore):
            async def put_object_file(
                self,
                key: str,
                source_path: Path,
                *,
                content_type: str = "application/octet-stream",
                content_sha256: str | None = None,
            ) -> StoredObjectMeta:
                if fail_portal_upload[0] and key.startswith("portals/"):
                    raise StorageError("simulated rustfs outage")
                upload_order.append(key)
                return await super().put_object_file(
                    key,
                    source_path,
                    content_type=content_type,
                    content_sha256=content_sha256,
                )

        snapshot_store = _RecordingStore(tmp_path / "s3")
        mirror_cache = MirrorCache(tmp_path / "work", max_mirror_disk_mb=64, allow_local_paths=True)
        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
            eidos_binary=str(fake_eidos),
            embed_internal_token="super-secret-embed-tok",
            portal_build_timeout_seconds=30,
        )
        worker = IndexerWorker(
            state_store=state_store,
            snapshot_store=snapshot_store,
            builder=builder,
            worker_id="portal-worker-1",
            lease_seconds=300,
        )

        # 1. Default portal_enabled=False skips portal build entirely
        repo = await state_store.create_repo(
            forge="bare_git", slug="acme/portal-app", clone_url=str(origin), max_snapshots=1
        )
        _run_git(["update-ref", "refs/heads/main", sha_1], cwd=origin)
        await state_store.enqueue_job(repo.id, trigger_source="admin")
        out_off = await worker.claim_and_process_one()
        assert out_off is not None and out_off.status == "succeeded"
        snap_off = await state_store.get_latest_snapshot(repo.id)
        assert snap_off is not None and snap_off.portal_prefix is None and snap_off.portal_warning is None
        assert not any(k.startswith("portals/") for k in upload_order)

        # 2. Enable globally; sha_1 builds immutable content-addressed portal uploading non-HTML first & index.html LAST
        upload_order.clear()
        await state_store.update_server_settings(portal_enabled=True)
        await state_store.enqueue_job(repo.id, trigger_source="admin")
        out_1 = await worker.claim_and_process_one()
        assert out_1 is not None and out_1.status == "succeeded"
        snap_1 = await state_store.get_latest_snapshot(repo.id)
        assert snap_1 is not None and snap_1.portal_prefix is not None
        assert snap_1.portal_prefix.startswith(f"portals/acme__portal-app--{repo.id}/{sha_1}-")
        assert validate_portal_prefix(snap_1.portal_prefix, repo_id=repo.id, commit_sha=sha_1) == snap_1.portal_prefix
        assert snap_1.portal_built_at is not None
        assert snap_1.portal_warning is None
        portal_uploads = [k for k in upload_order if k.startswith("portals/")]
        assert portal_uploads[-1].endswith("/index.html")
        assert not any(k.endswith(".map") for k in portal_uploads)
        assert await snapshot_store.head_object(f"{snap_1.portal_prefix}/assets/portal-a09faa7e733a.js") is not None

        # M10: rebuilding the SAME commit with changed portal output emits a NEW immutable prefix without overwriting!
        first_sha1_prefix = snap_1.portal_prefix
        mode_file.write_text("portal_v2", encoding="utf-8")
        await state_store.enqueue_job(repo.id, trigger_source="admin")
        out_1_v2 = await worker.claim_and_process_one()
        assert out_1_v2 is not None and out_1_v2.status == "succeeded"
        snap_1_v2 = await state_store.get_latest_snapshot(repo.id)
        assert snap_1_v2 is not None and snap_1_v2.portal_prefix is not None
        assert snap_1_v2.portal_prefix != first_sha1_prefix
        assert snap_1_v2.portal_prefix.startswith(f"portals/acme__portal-app--{repo.id}/{sha_1}-")
        assert await snapshot_store.head_object(f"{first_sha1_prefix}/index.html") is not None
        assert await snapshot_store.head_object(f"{snap_1_v2.portal_prefix}/index.html") is not None
        mode_file.write_text("ok", encoding="utf-8")

        # Plant a prefix-colliding sibling bundle (`{sha_1}extra/`) to verify trailing '/' boundary safety
        collider_key = f"portals/acme__portal-app--{repo.id}/{sha_1}extra/index.html"
        await snapshot_store.put_object_bytes(collider_key, b"keep-me")

        # 3. Fail-open scenarios: CLI error (with secret scrubbing), symlink file/dir, missing index, and upload failure
        for bad_mode, expected_substr in (
            ("portal_fail", "portal build failed"),
            ("portal_symlink_file", "symlink"),
            ("portal_symlink_dir", "symlink"),
            ("portal_missing_index", "missing required index.html"),
        ):
            mode_file.write_text(bad_mode, encoding="utf-8")
            await state_store.enqueue_job(repo.id, trigger_source="admin")
            res = await worker.claim_and_process_one()
            assert res is not None and res.status == "succeeded"
            snap_warn = await state_store.get_latest_snapshot(repo.id)
            assert snap_warn is not None
            assert snap_warn.portal_prefix is None
            assert snap_warn.portal_warning is not None and expected_substr in snap_warn.portal_warning
            assert "super-secret-embed-tok" not in snap_warn.portal_warning

        mode_file.write_text("ok", encoding="utf-8")
        fail_portal_upload[0] = True
        upload_order.clear()
        await state_store.enqueue_job(repo.id, trigger_source="admin")
        res_up = await worker.claim_and_process_one()
        fail_portal_upload[0] = False
        assert res_up is not None and res_up.status == "succeeded"
        snap_up_fail = await state_store.get_latest_snapshot(repo.id)
        assert snap_up_fail is not None and snap_up_fail.portal_prefix is None
        assert snap_up_fail.portal_warning is not None and "portal upload failed" in snap_up_fail.portal_warning
        assert not any(k.endswith("/index.html") for k in upload_order)

        # 4. Build sha_2 with portal enabled; max_snapshots=1 prunes sha_1 DB row while keeping S3 portal intact
        # during the M11 grace window (avoiding breaking active 3600s portal tickets), then aged GC sweeps sha_1!
        await state_store.enqueue_job(repo.id, trigger_source="admin")
        res_restore = await worker.claim_and_process_one()
        assert res_restore is not None and res_restore.status == "succeeded"
        snap_1_restored = await state_store.get_latest_snapshot(repo.id)
        assert snap_1_restored is not None and snap_1_restored.portal_prefix is not None
        sha1_restored_prefix = snap_1_restored.portal_prefix

        _run_git(["update-ref", "refs/heads/main", sha_2], cwd=origin)
        await state_store.enqueue_job(repo.id, trigger_source="admin")
        out_2 = await worker.claim_and_process_one()
        assert out_2 is not None and out_2.status == "succeeded"
        snap_2 = await state_store.get_latest_snapshot(repo.id)
        assert snap_2 is not None and snap_2.portal_prefix is not None
        sha2_prefix = snap_2.portal_prefix
        assert sha2_prefix.startswith(f"portals/acme__portal-app--{repo.id}/{sha_2}-")
        # Immediately after commit, sha_1 portal stays readable during grace window; sha_2 active portal is live
        assert await snapshot_store.head_object(f"{sha1_restored_prefix}/index.html") is not None
        assert await snapshot_store.head_object(f"{sha2_prefix}/index.html") is not None
        assert await snapshot_store.head_object(collider_key) is not None

        # 5. OrphanGarbageCollector sweeps aged unreferenced portal objects (O(1) 3-segment lookup) + stray keys
        recent_orphan = f"portals/acme__portal-app--{repo.id}/99999999/index.html"
        stray_orphan = "portals/stray-top-level.txt"
        await snapshot_store.put_object_bytes(recent_orphan, b"recent")
        await snapshot_store.put_object_bytes(stray_orphan, b"stray")
        # Also verify prefix boundary: active sha2_prefix must NOT shield {sha2_prefix}extra/
        stale_collider = f"{sha2_prefix}extra/index.html"
        await snapshot_store.put_object_bytes(stale_collider, b"stale-collider")
        aged_sha1_objects = await snapshot_store.list_objects(f"{sha1_restored_prefix}/")
        old_ts = (now_holder[0] - timedelta(hours=3)).timestamp()
        for aged_key in (collider_key, stale_collider, stray_orphan, *(o.key for o in aged_sha1_objects)):
            aged_path = snapshot_store.root_dir / aged_key
            os.utime(aged_path, (old_ts, old_ts))

        gc = OrphanGarbageCollector(
            state_store=state_store,
            snapshot_store=snapshot_store,
            lease_seconds=300,
            orphan_min_age_seconds=3600,
            clock=lambda: now_holder[0],
        )
        gc_res = await gc.run_once()
        assert gc_res.acquired_lock is True
        assert gc_res.deleted >= 3 + len(aged_sha1_objects)
        assert await snapshot_store.head_object(f"{sha1_restored_prefix}/index.html") is None
        assert await snapshot_store.head_object(collider_key) is None
        assert await snapshot_store.head_object(stale_collider) is None
        assert await snapshot_store.head_object(stray_orphan) is None
        assert await snapshot_store.head_object(recent_orphan) is not None
        assert await snapshot_store.head_object(f"{sha2_prefix}/index.html") is not None

        # 6. Direct M38 assertions: _collect_portal_files rejects FIFOs/special files and
        # delete_pruned_snapshot_keys expands trailing-'/' portal prefixes cleanly!
        from worker_indexer.services import builder as builder_mod

        fifo_dir = tmp_path / "portal-fifo-inv"
        fifo_dir.mkdir()
        (fifo_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")
        os.mkfifo(fifo_dir / "pipe.js")
        with pytest.raises(StorageError, match="non-regular"):
            builder_mod._collect_portal_files(fifo_dir, repo_id=repo.id, commit_sha=sha_1)

        pruned_prefix = f"portals/repo-{repo.id}/{'c' * 40}-0000111122223333"
        await snapshot_store.put_object_bytes(f"{pruned_prefix}/index.html", b"<html>old</html>")
        await snapshot_store.put_object_bytes(f"{pruned_prefix}/assets/app.js", b"console.log(1);")
        deleted_keys = await builder_mod.delete_pruned_snapshot_keys(snapshot_store, [f"{pruned_prefix}/"])
        assert set(deleted_keys) == {f"{pruned_prefix}/index.html", f"{pruned_prefix}/assets/app.js"}
        assert await snapshot_store.head_object(f"{pruned_prefix}/index.html") is None
        assert await snapshot_store.head_object(f"{pruned_prefix}/assets/app.js") is None

    asyncio.run(_run())


def test_portal_builder_timeout_missing_eidos_symlink_eidos_and_bundle_caps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify portal build timeout, missing eidos/, symlink eidos/ pre-subprocess rejection, and bundle size/count caps."""
    from worker_indexer.services import builder as builder_mod

    state_store = _new_fake_store()
    snapshot_store = FilesystemSnapshotStore(tmp_path / "s3")
    mirror_cache = MirrorCache(tmp_path / "work", max_mirror_disk_mb=64, allow_local_paths=True)

    cli_invocations: list[list[str]] = []
    slow_script = tmp_path / "slow-eidos"
    slow_script.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import sys, time
            time.sleep(5)
            sys.exit(0)
            """
        ),
        encoding="utf-8",
    )
    os.chmod(slow_script, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP)

    builder = IncrementalSnapshotBuilder(
        state_store=state_store,
        snapshot_store=snapshot_store,
        mirror_cache=mirror_cache,
        eidos_binary=str(slow_script),
        portal_build_timeout_seconds=1,
    )

    async def _run() -> None:
        repo = await state_store.create_repo(forge="github", slug="acme/edge-portal")
        sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

        # 1. Missing eidos/ directory fails open cleanly without launching subprocess
        wt_missing = tmp_path / "wt-missing"
        wt_missing.mkdir()
        pfx, files, warn = await builder._run_optional_portal_build(
            repo, wt_missing, tmp_path / "out-missing", commit_sha=sha, portal_enabled=True
        )
        assert pfx is None and files == ()
        assert warn is not None and "eidos/ directory not found" in warn

        # 2. Symlink eidos/ directory is rejected BEFORE spawning eidos portal build
        wt_sym = tmp_path / "wt-sym"
        wt_sym.mkdir()
        outside_dir = tmp_path / "outside-target"
        outside_dir.mkdir()
        os.symlink(outside_dir, wt_sym / "eidos")

        orig_run = builder._run_eidos_cli

        async def _spy_run(
            args: Sequence[str],
            *,
            cwd: Path,
            extra_env: Mapping[str, str] | None = None,
            timeout: int,
        ) -> tuple[int, str, str]:
            cli_invocations.append(list(args))
            return await orig_run(args, cwd=cwd, extra_env=extra_env, timeout=timeout)

        builder._run_eidos_cli = _spy_run  # type: ignore[method-assign]
        pfx_s, files_s, warn_s = await builder._run_optional_portal_build(
            repo, wt_sym, tmp_path / "out-sym", commit_sha=sha, portal_enabled=True
        )
        assert pfx_s is None and files_s == ()
        assert warn_s is not None and "must not be a symlink" in warn_s
        assert cli_invocations == []

        # 3. Portal build subprocess timeout fails open to portal_warning
        wt_ok = tmp_path / "wt-timeout"
        (wt_ok / "eidos").mkdir(parents=True)
        pfx_t, files_t, warn_t = await builder._run_optional_portal_build(
            repo, wt_ok, tmp_path / "out-timeout", commit_sha=sha, portal_enabled=True
        )
        assert pfx_t is None and files_t == ()
        assert warn_t is not None and "timed out" in warn_t
        assert len(cli_invocations) == 1
        assert "--no-single-file" in cli_invocations[0]

        # 4. Concurrent upload ordering: non-HTML assets upload concurrently and fail-before-index prevents index.html upload
        partial_fail_uploads: list[str] = []

        class _PartialFailStore(FilesystemSnapshotStore):
            async def put_object_file(
                self,
                key: str,
                source_path: Path,
                *,
                content_type: str = "application/octet-stream",
                content_sha256: str | None = None,
            ) -> StoredObjectMeta:
                partial_fail_uploads.append(key)
                if key.endswith("bad.js"):
                    raise StorageError("boom on asset")
                return await super().put_object_file(
                    key,
                    source_path,
                    content_type=content_type,
                    content_sha256=content_sha256,
                )

        bundle_dir = tmp_path / "bundle-partial"
        bundle_dir.mkdir()
        (bundle_dir / "good.js").write_text("console.log(1);", encoding="utf-8")
        (bundle_dir / "bad.js").write_text("console.log(2);", encoding="utf-8")
        (bundle_dir / "index.html").write_text("<html></html>", encoding="utf-8")
        collected = builder_mod._collect_portal_files(bundle_dir, repo_id=repo.id, commit_sha=sha)
        assert collected[-1][0].endswith("/index.html")

        pf_builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=_PartialFailStore(tmp_path / "s3-pf"),
            mirror_cache=mirror_cache,
        )
        dummy_snap = SnapshotCreate(
            repo_id=repo.id,
            commit_sha=sha,
            branch="main",
            schema_version="2.0",
            embedding_schema_version="",
            uncompressed_sha256="a" * 64,
            uncompressed_bytes=1,
            zstd_object_key="snapshots/a.zst",
            zstd_sha256="a" * 64,
            zstd_bytes=1,
            gzip_object_key="snapshots/a.gz",
            gzip_sha256="a" * 64,
            gzip_bytes=1,
            portal_prefix=f"portals/repo-{repo.id}/{sha}",
            portal_built_at=datetime.now(UTC),
        )
        artifacts = builder_mod.BuildArtifacts(
            snapshot=dummy_snap,
            zstd_path=bundle_dir / "good.js",
            gzip_path=bundle_dir / "good.js",
            is_default_head=True,
            seeded_from_snapshot_id=None,
            seed_outcome="miss",
            embedding_warning=None,
            portal_files=collected,
        )
        res_snap = await pf_builder.upload_portal_artifacts(artifacts)
        assert res_snap.portal_prefix is None
        assert res_snap.portal_warning is not None and "portal upload failed" in res_snap.portal_warning
        assert not any(k.endswith("/index.html") for k in partial_fail_uploads)

    asyncio.run(_run())

    # 5. Bundle size & file count caps in _collect_portal_files
    cap_dir = tmp_path / "bundle-caps"
    cap_dir.mkdir()
    (cap_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    (cap_dir / "a.js").write_bytes(b"x" * 64)
    (cap_dir / "b.js").write_bytes(b"y" * 64)

    monkeypatch.setattr(builder_mod, "MAX_PORTAL_FILE_BYTES", 32)
    with pytest.raises(StorageError, match="exceeds maximum size"):
        builder_mod._collect_portal_files(cap_dir, repo_id=1, commit_sha="a" * 40)

    monkeypatch.setattr(builder_mod, "MAX_PORTAL_FILE_BYTES", 1024)
    monkeypatch.setattr(builder_mod, "MAX_PORTAL_TOTAL_BYTES", 100)
    with pytest.raises(StorageError, match="exceeds maximum total size"):
        builder_mod._collect_portal_files(cap_dir, repo_id=1, commit_sha="a" * 40)

    monkeypatch.setattr(builder_mod, "MAX_PORTAL_TOTAL_BYTES", 10_000)
    monkeypatch.setattr(builder_mod, "MAX_PORTAL_FILES", 2)
    with pytest.raises(StorageError, match="exceeds maximum file count"):
        builder_mod._collect_portal_files(cap_dir, repo_id=1, commit_sha="a" * 40)


def _assert_seed_from_latest_snapshot_branch_fallback(tmp_path: Path) -> None:
    """Shared assertions: new tracked branch seeds from default_branch snapshot, then prefers its own branch snapshot."""

    async def _run() -> None:
        from factory_core.db.types import SnapshotCreate

        tmp_path.mkdir(parents=True, exist_ok=True)
        state_store = _new_fake_store()
        snapshot_store = FilesystemSnapshotStore(tmp_path / "snaps")
        mirror_cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
        )
        repo = await state_store.create_repo(
            forge="github",
            slug="acme/seed-fallback",
            default_branch="main",
            tracked_branches=["main", "release/*"],
        )

        def _make_seed_bytes(tag: str) -> bytes:
            db_file = tmp_path / f"{tag}.db"
            conn = sqlite3.connect(str(db_file))
            conn.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("INSERT INTO meta VALUES ('tag', ?)", (tag,))
            conn.commit()
            conn.close()
            return zstd.compress(db_file.read_bytes())

        main_zst = _make_seed_bytes("main")
        rel_zst = _make_seed_bytes("release")
        await snapshot_store.put_object_bytes("snapshots/main.zst", main_zst)
        await snapshot_store.put_object_bytes("snapshots/rel.zst", rel_zst)

        digest = hashlib.sha256(b"x").hexdigest()
        s_main = await state_store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo.id,
                commit_sha="1" * 40,
                branch="main",
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                uncompressed_bytes=10,
                zstd_object_key="snapshots/main.zst",
                zstd_sha256=digest,
                zstd_bytes=len(main_zst),
                gzip_object_key="snapshots/main.gz",
                gzip_sha256=digest,
                gzip_bytes=10,
            ),
            update_latest=True,
        )

        wt_dir = tmp_path / "wt1"
        tmp_dir = tmp_path / "tmp1"
        wt_dir.mkdir()
        tmp_dir.mkdir()
        seed_id_1, outcome_1 = await builder._seed_from_latest_snapshot(repo, wt_dir, tmp_dir, branch="release/2.x")
        assert seed_id_1 == s_main.id and outcome_1 == "hit"

        s_rel = await state_store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo.id,
                commit_sha="2" * 40,
                branch="release/2.x",
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                uncompressed_bytes=10,
                zstd_object_key="snapshots/rel.zst",
                zstd_sha256=digest,
                zstd_bytes=len(rel_zst),
                gzip_object_key="snapshots/rel.gz",
                gzip_sha256=digest,
                gzip_bytes=10,
            ),
            update_latest=True,
        )
        seed_id_2, outcome_2 = await builder._seed_from_latest_snapshot(repo, wt_dir, tmp_dir, branch="release/2.x")
        assert seed_id_2 == s_rel.id and outcome_2 == "hit"

    asyncio.run(_run())


def test_seed_from_latest_snapshot_prefers_branch_then_falls_back_to_default(tmp_path: Path) -> None:
    """New tracked branch seeds from default_branch snapshot when absent, then prefers its own branch snapshot."""
    _assert_seed_from_latest_snapshot_branch_fallback(tmp_path)


def test_c1_h6_m16_m38_symlink_wal_purge_fifo_corrupt_quick_check_and_killpg(tmp_path: Path) -> None:
    """M38 + C1 + H6 + M16: verify _collect_portal_files FIFO rejection, Git-committed symlinks & -wal/-shm/-journal
    purge before seeding, O_NOFOLLOW + atomic replace seeding, export_clean_sqlite_backup symlink/containment checks,
    PRAGMA quick_check fallback on corrupt SQLite seeds (with valid 16-byte header) & corrupt exports, and killpg on
    eidos CLI timeout.
    """
    import signal
    import time

    from worker_indexer.services import builder as builder_mod

    # 1. M38: _collect_portal_files rejects FIFOs / special files!
    fifo_dir = tmp_path / "portal-fifo"
    fifo_dir.mkdir()
    (fifo_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    os.mkfifo(fifo_dir / "pipe.js")
    with pytest.raises(StorageError, match="non-regular"):
        builder_mod._collect_portal_files(fifo_dir, repo_id=1, commit_sha="a" * 40)

    # 2. C1: Reject symlinks on eidos, eidos/.cache, index.db, index.db-wal, and purge committed DB/WAL/SHM/journal!
    outside_target = tmp_path / "outside-secret.db"
    outside_target.write_bytes(b"SENSITIVE_HOST_FILE")

    wt_sym_eidos = tmp_path / "wt-sym-eidos"
    wt_sym_eidos.mkdir()
    os.symlink(tmp_path, wt_sym_eidos / "eidos")
    with pytest.raises(SnapshotBuildError, match="symlink"):
        builder_mod._validate_and_sanitize_worktree_cache(wt_sym_eidos)

    wt_sym_cache = tmp_path / "wt-sym-cache"
    (wt_sym_cache / "eidos").mkdir(parents=True)
    os.symlink(tmp_path, wt_sym_cache / "eidos" / ".cache")
    with pytest.raises(SnapshotBuildError, match="symlink"):
        builder_mod._validate_and_sanitize_worktree_cache(wt_sym_cache)

    wt_sym_db = tmp_path / "wt-sym-db"
    (wt_sym_db / "eidos" / ".cache").mkdir(parents=True)
    os.symlink(outside_target, wt_sym_db / "eidos" / ".cache" / "index.db")
    with pytest.raises(SnapshotBuildError, match="symlink"):
        builder_mod._validate_and_sanitize_worktree_cache(wt_sym_db)
    assert outside_target.read_bytes() == b"SENSITIVE_HOST_FILE"

    wt_sym_wal = tmp_path / "wt-sym-wal"
    (wt_sym_wal / "eidos" / ".cache").mkdir(parents=True)
    os.symlink(outside_target, wt_sym_wal / "eidos" / ".cache" / "index.db-wal")
    with pytest.raises(SnapshotBuildError, match="symlink"):
        builder_mod._validate_and_sanitize_worktree_cache(wt_sym_wal)

    # Non-directory eidos and eidos/.cache and non-regular index.db (directory/FIFO) are rejected too
    wt_file_eidos = tmp_path / "wt-file-eidos"
    wt_file_eidos.mkdir()
    (wt_file_eidos / "eidos").write_text("not a dir", encoding="utf-8")
    with pytest.raises(SnapshotBuildError, match="must be a directory"):
        builder_mod._validate_and_sanitize_worktree_cache(wt_file_eidos)

    wt_file_cache = tmp_path / "wt-file-cache"
    (wt_file_cache / "eidos").mkdir(parents=True)
    (wt_file_cache / "eidos" / ".cache").write_text("not a dir", encoding="utf-8")
    with pytest.raises(SnapshotBuildError, match="must be a directory"):
        builder_mod._validate_and_sanitize_worktree_cache(wt_file_cache)

    wt_dir_db = tmp_path / "wt-dir-db"
    (wt_dir_db / "eidos" / ".cache" / "index.db").mkdir(parents=True)
    with pytest.raises(SnapshotBuildError, match="non-regular"):
        builder_mod._validate_and_sanitize_worktree_cache(wt_dir_db)

    # export_clean_sqlite_backup rejects symlink src_db, symlink -wal sidecar, and worktree escapes!
    with pytest.raises(SnapshotBuildError, match="symlink"):
        export_clean_sqlite_backup(
            wt_sym_db / "eidos" / ".cache" / "index.db",
            tmp_path / "out-sym.db",
            worktree_root=wt_sym_db,
        )
    wt_export_wal = tmp_path / "wt-export-wal"
    (wt_export_wal / "eidos" / ".cache").mkdir(parents=True)
    valid_src = wt_export_wal / "eidos" / ".cache" / "index.db"
    conn = sqlite3.connect(str(valid_src))
    conn.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()
    conn.close()
    # Plant symlink sidecar AFTER closing SQLite so SQLite does not delete it on close
    os.symlink(outside_target, wt_export_wal / "eidos" / ".cache" / "index.db-wal")
    with pytest.raises(SnapshotBuildError, match="symlink"):
        export_clean_sqlite_backup(valid_src, tmp_path / "out-wal-sym.db", worktree_root=wt_export_wal)
    with pytest.raises(SnapshotBuildError, match="outside worktree root"):
        export_clean_sqlite_backup(outside_target, tmp_path / "out-esc.db", worktree_root=wt_export_wal)
    with pytest.raises(SnapshotBuildError, match="symlink"):
        export_clean_sqlite_backup(wt_sym_db / "eidos" / ".cache" / "index.db", tmp_path / "out-no-root.db")
    with pytest.raises(SnapshotBuildError, match="regular SQLite"):
        export_clean_sqlite_backup(wt_dir_db / "eidos" / ".cache" / "index.db", tmp_path / "out-dir-db.db")

    # 3. C1 + H6: Real Git-committed index.db + -wal/-shm/-journal sidecars AND git-committed symlinks + corrupt seed!
    async def _run() -> None:
        origin, _shas = _create_bare_origin_with_commits(tmp_path / "origins-c1", "poisoned", count=1)
        work = tmp_path / "origins-c1" / "poisoned-src"
        cache_dir = work / "eidos" / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Commit a poisoned index.db + -wal/-shm/-journal sidecars AND a git symlink in eidos/!
        poison_conn = sqlite3.connect(str(cache_dir / "index.db"))
        poison_conn.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)")
        poison_conn.execute("INSERT INTO metadata VALUES ('build_seq', 'POISONED_COMMITTED_DB')")
        poison_conn.commit()
        poison_conn.close()
        (cache_dir / "index.db-wal").write_bytes(b"poison-wal")
        (cache_dir / "index.db-shm").write_bytes(b"poison-shm")
        (cache_dir / "index.db-journal").write_bytes(b"poison-journal")
        os.symlink("/etc/hosts", work / "eidos" / "evil-link.md")
        _run_git(["add", "."], cwd=work)
        _run_git(["commit", "-m", "commit poisoned cache and symlink"], cwd=work)
        _run_git(["push", "origin", "main"], cwd=work)

        log_file = tmp_path / "c1-cli.log"
        mode_file = tmp_path / "c1-mode.txt"
        fake_eidos = _write_fake_eidos_cli(tmp_path / "c1-eidos", log_file, mode_file)
        state_store = _new_fake_store()
        snapshot_store = FilesystemSnapshotStore(tmp_path / "c1-s3")
        mirror_cache = MirrorCache(tmp_path / "c1-work", allow_local_paths=True)
        repo = await state_store.create_repo(forge="bare_git", slug="acme/poisoned", clone_url=str(origin))

        # Verify core.symlinks=false prevents OS symlink creation on checkout
        with mirror_cache.acquire_worktree(repo, job_id=1) as wt:
            assert not (wt.worktree_path / "eidos" / "evil-link.md").is_symlink()

        builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
            eidos_binary=str(fake_eidos),
        )
        # First cold build purges repo-committed index.db & sidecars before running eidos!
        res1 = await builder.build_and_publish(repo, job_id=2)
        calls = _read_cli_log(log_file)
        assert calls[0]["prior_seed_marker"] is None  # Poisoned committed DB was purged!

        # H6: Replace latest snapshot with valid SQLite 16-byte header + corrupted B-tree body!
        valid_db = tmp_path / "valid-seed.db"
        c = sqlite3.connect(str(valid_db))
        c.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, body TEXT)")
        for i in range(50):
            c.execute("INSERT INTO items VALUES (?, ?)", (i, "x" * 200))
        c.commit()
        c.close()
        raw_bytes = bytearray(valid_db.read_bytes())
        assert bytes(raw_bytes[:16]) == b"SQLite format 3\x00"
        # Corrupt interior B-tree page while preserving 16-byte SQLite magic header!
        for pos in range(4096, min(len(raw_bytes), 8192)):
            raw_bytes[pos] = 0xFF
        await snapshot_store.put_object_bytes(res1.snapshot.zstd_object_key, zstd.compress(bytes(raw_bytes)))

        res2 = await builder.build_and_publish(repo, job_id=3)
        assert res2.seed_outcome == "corrupt"
        assert _read_cli_log(log_file)[-1]["prior_seed_marker"] is None

        # H6: Exported SQLite failing PRAGMA quick_check raises SnapshotBuildError before upload!
        corrupt_src = tmp_path / "corrupt-export.db"
        corrupt_src.write_bytes(bytes(raw_bytes))
        with pytest.raises(SnapshotBuildError, match="SQLite backup/metadata inspection failed"):
            export_clean_sqlite_backup(corrupt_src, tmp_path / "corrupt-out.db")

        # M16: _run_eidos_cli timeout kills grandchild process group!
        gc_pid_file = tmp_path / "eidos-grandchild.pid"
        hang_eidos = tmp_path / "hang-eidos"
        hang_eidos.write_text(
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import subprocess, sys, time
                from pathlib import Path
                gc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
                Path({str(gc_pid_file)!r}).write_text(str(gc.pid), encoding="utf-8")
                time.sleep(30)
                """
            ),
            encoding="utf-8",
        )
        os.chmod(hang_eidos, 0o755)
        hang_builder = IncrementalSnapshotBuilder(
            state_store=state_store,
            snapshot_store=snapshot_store,
            mirror_cache=mirror_cache,
            eidos_binary=str(hang_eidos),
            build_timeout_seconds=1,
        )
        with pytest.raises(TimeoutError):
            await hang_builder._run_eidos_cli(["index", "sync"], cwd=tmp_path, timeout=1)
        if gc_pid_file.is_file():
            gc_pid = int(gc_pid_file.read_text(encoding="utf-8").strip())
            deadline = time.monotonic() + 2.0
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(gc_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            if alive:
                os.kill(gc_pid, signal.SIGKILL)
            assert not alive, f"Grandchild PID {gc_pid} survived eidos CLI timeout!"

        # H8: delete_pruned_snapshot_keys expands portals/ prefix and skips unexpected non-portals/ prefixes
        await snapshot_store.put_object_bytes("portals/repo-99/abcdef01-1234567890abcdef/index.html", b"<html/>")
        await snapshot_store.put_object_bytes("snapshots/repo-99/abcdef01/keep.zst", b"keep")
        deleted_list = await builder_mod.delete_pruned_snapshot_keys(
            snapshot_store,
            ["portals/repo-99/abcdef01-1234567890abcdef/", "snapshots/repo-99/"],
        )
        assert deleted_list == ["portals/repo-99/abcdef01-1234567890abcdef/index.html"]
        assert await snapshot_store.head_object("snapshots/repo-99/abcdef01/keep.zst") is not None

        # H13: drain_background_cleanups awaits still-running enter_task AND its deferred __exit__ cleanup!
        enter_go = threading.Event()
        exit_ran = threading.Event()

        @contextlib.contextmanager
        def _blocked_enter(*_a: object, **_kw: object) -> Generator[CheckedOutWorktree]:
            enter_go.wait(timeout=5.0)
            try:
                yield CheckedOutWorktree(
                    repo_id=repo.id,
                    mirror_path=tmp_path / "m.git",
                    worktree_path=tmp_path / "wt-fake",
                    commit_sha="a" * 40,
                    branch="main",
                    is_default_head=True,
                )
            finally:
                exit_ran.set()

        orig_acq = mirror_cache.acquire_worktree
        mirror_cache.acquire_worktree = _blocked_enter  # type: ignore[method-assign]
        try:
            t = asyncio.create_task(builder.build_artifacts(repo, export_dir=tmp_path / "exp-drain"))
            await asyncio.sleep(0.05)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
            assert len(builder._pending_enter_tasks) == 1
            drain_task = asyncio.create_task(builder.drain_background_cleanups())
            await asyncio.sleep(0.05)
            assert not drain_task.done()
            enter_go.set()
            await asyncio.wait_for(drain_task, timeout=2.0)
            assert exit_ran.is_set()
            assert len(builder._pending_enter_tasks) == 0
            assert len(builder._background_cleanup_tasks) == 0
        finally:
            mirror_cache.acquire_worktree = orig_acq  # type: ignore[method-assign]

    asyncio.run(_run())
