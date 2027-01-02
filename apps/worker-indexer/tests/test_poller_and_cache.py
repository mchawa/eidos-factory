"""Tests for MirrorCache LRU eviction, GIT_ASKPASS security, and leader-elected RepoPoller."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import random
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from factory_core.db.types import POLLER_LEADER_LOCK_KEY, RepoRecord
from worker_indexer.api.health import IndexerMetrics
from worker_indexer.services.mirror_cache import (
    MirrorCache,
    MirrorCacheError,
    resolve_repo_clone_source,
    validate_commit_sha,
)
from worker_indexer.services.poller import RepoPoller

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


def _create_bare_repo(root: Path, name: str, *, payload_kb: int = 8, commits: int = 1) -> tuple[Path, list[str]]:
    origin = root / f"{name}.git"
    work = root / f"{name}-work"
    origin.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    _run_git(["init", "--bare", "--initial-branch=main", str(origin)], cwd=root)
    _run_git(["init", "--initial-branch=main", str(work)], cwd=root)
    _run_git(["remote", "add", "origin", str(origin)], cwd=work)

    shas: list[str] = []
    for idx in range(commits):
        # Deterministic incompressible-ish bytes so bare git mirrors occupy measurable disk space
        data = bytes(((i * 31 + idx * 17 + len(name)) % 251) for i in range(payload_kb * 1024))
        (work / f"blob_{idx}.bin").write_bytes(data)
        _run_git(["add", "."], cwd=work)
        _run_git(["commit", "-m", f"c{idx}"], cwd=work)
        shas.append(_run_git(["rev-parse", "HEAD"], cwd=work))
    _run_git(["push", "-u", "origin", "main"], cwd=work)
    return origin, shas


@pytest.mark.invariant
def test_mirror_lru_eviction_and_leader_elected_poller(tmp_path: Path) -> None:
    """INV-INDEXER-MIRROR-LRU-AND-POLLER: verify MirrorCache LRU disk eviction, secret-env denylist/allowlist
    and ephemeral 0o700 GIT_ASKPASS + hardened git flags, and leader-elected concurrent git ls-remote poller
    with jitter and exponential failure backoff.
    """

    async def _run() -> None:
        origins_dir = tmp_path / "origins"
        o1, s1 = _create_bare_repo(origins_dir, "repo-one", payload_kb=32)
        o2, s2 = _create_bare_repo(origins_dir, "repo-two", payload_kb=32)
        o3, s3 = _create_bare_repo(origins_dir, "repo-three", payload_kb=32)

        now_holder = [datetime(2026, 12, 30, 14, 0, 0, tzinfo=UTC)]
        state_store = _new_fake_store(clock=lambda: now_holder[0])
        await state_store.update_server_settings(default_poll_interval_seconds=120)

        r1 = await state_store.create_repo(forge="bare_git", slug="org/repo-one", clone_url=str(o1))
        r2 = await state_store.create_repo(forge="bare_git", slug="org/repo-two", clone_url=str(o2))
        r3 = await state_store.create_repo(forge="bare_git", slug="org/repo-three", clone_url=str(o3))
        r_bad = await state_store.create_repo(
            forge="bare_git",
            slug="org/repo-broken",
            clone_url=str(tmp_path / "nonexistent-origin.git"),
        )

        # 1. Measure single mirror size and set budget to hold ~2 mirrors (triggering LRU eviction on 3rd)
        probe_cache = MirrorCache(tmp_path / "probe", max_mirror_disk_mb=64, allow_local_paths=True)
        probe_cache.sync_mirror(r1)
        one_mirror_bytes = probe_cache.total_mirror_disk_bytes()
        assert one_mirror_bytes > 0

        budget_bytes = int(one_mirror_bytes * 2.4)
        cache = MirrorCache(
            tmp_path / "work",
            max_mirror_disk_bytes=budget_bytes,
            allow_local_paths=True,
        )

        _, sha1, is_head1, ev1 = cache.sync_mirror(r1)
        assert sha1 == s1[-1] and is_head1 is True and ev1 == []
        _, sha2, is_head2, ev2 = cache.sync_mirror(r2)
        assert sha2 == s2[-1] and is_head2 is True and ev2 == []

        # Touch r1 so r2 becomes the least-recently-used mirror
        cache.sync_mirror(r1)
        assert cache.cached_repo_ids() == [r2.id, r1.id]

        # Syncing r3 exceeds budget -> evicts oldest unused mirror (r2) while keeping r1 and r3
        _, sha3, _, ev3 = cache.sync_mirror(r3)
        assert sha3 == s3[-1]
        assert ev3 == [r2.id]
        assert not cache.mirror_path(r2.id).exists()
        assert cache.mirror_path(r1.id).is_dir()
        assert cache.mirror_path(r3.id).is_dir()

        # Verify a pinned (in-use) mirror is NEVER evicted even if it is oldest
        with cache.acquire_worktree(r1) as wt1:
            assert wt1.worktree_path.is_dir()
            # Syncing r2 while r1 is pinned must evict r3 instead of r1!
            _, _, _, ev_pinned = cache.sync_mirror(r2)
            assert r1.id not in ev_pinned
            assert cache.mirror_path(r1.id).is_dir()
        assert not wt1.worktree_path.exists()

        # 2. Enforce secret-env built-in denylist + ALLOWED_SECRET_ENVS BEFORE GIT_ASKPASS + verify 0o700 + hardened flags
        spy_log = tmp_path / "git-spy.log"
        spy_git = tmp_path / "spy-git"
        spy_git.write_text(
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import os, stat, sys
                from pathlib import Path
                import orjson

                askpass = os.environ.get("GIT_ASKPASS")
                askpass_mode = None
                askpass_user_out = None
                askpass_pass_out = None
                if askpass and Path(askpass).exists():
                    askpass_mode = oct(stat.S_IMODE(Path(askpass).stat().st_mode))
                    import subprocess
                    askpass_user_out = subprocess.check_output([askpass, "Username for host:"], text=True).strip()
                    askpass_pass_out = subprocess.check_output([askpass, "Password for host:"], text=True).strip()

                Path({str(spy_log)!r}).write_bytes(orjson.dumps({{
                    "argv": sys.argv[1:],
                    "askpass": askpass,
                    "askpass_mode": askpass_mode,
                    "askpass_user_out": askpass_user_out,
                    "askpass_pass_out": askpass_pass_out,
                    "terminal_prompt": os.environ.get("GIT_TERMINAL_PROMPT"),
                    "leaked_db": os.environ.get("DATABASE_URL"),
                }}))
                if "fail-token" in " ".join(sys.argv[1:]):
                    sys.stderr.write("auth error for " + os.environ.get("EIDOS_GIT_ASKPASS_TOKEN", ""))
                    sys.exit(128)
                print("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\trefs/heads/main")
                """
            ),
            encoding="utf-8",
        )
        os.chmod(spy_git, 0o755)

        secret_val = "example-forge-credential-998877"
        sec_cache = MirrorCache(
            tmp_path / "sec-work",
            git_binary=str(spy_git),
            allowed_secret_envs={"GITHUB_TOKEN", "GITLAB_TOKEN"},
            host_env={
                "PATH": os.environ.get("PATH", ""),
                "DATABASE_URL": "postgresql://blocked",
                "GITHUB_TOKEN": secret_val,
                "GITLAB_TOKEN": secret_val,
                "UNLISTED_TOKEN": "should-be-blocked",
            },
        )

        # Built-in denylist rejected before askpass
        denied_repo = await state_store.create_repo(
            forge="github", slug="acme/denied", token_env="DATABASE_URL", enabled=False
        )
        with pytest.raises(MirrorCacheError, match="forbidden"):
            sec_cache.ls_remote_head(denied_repo)

        # Env outside ALLOWED_SECRET_ENVS rejected before askpass
        unlisted_repo = await state_store.create_repo(
            forge="github", slug="acme/unlisted", token_env="UNLISTED_TOKEN", enabled=False
        )
        with pytest.raises(MirrorCacheError, match="ALLOWED_SECRET_ENVS"):
            sec_cache.ls_remote_head(unlisted_repo)

        # Allowed GitLab token creates 0o700 GIT_ASKPASS, sets hardened flags + protocol.file.allow=never, cleans up!
        gl_repo = await state_store.create_repo(
            forge="gitlab", slug="acme/allowed-gl", token_env="GITLAB_TOKEN", enabled=False
        )
        sha_remote = sec_cache.ls_remote_head(gl_repo)
        assert sha_remote == "a" * 40
        import orjson

        spy_data = orjson.loads(spy_log.read_bytes())
        assert spy_data["askpass_mode"] == "0o700"
        assert spy_data["askpass_user_out"] == "oauth2"
        assert spy_data["askpass_pass_out"] == secret_val
        assert spy_data["terminal_prompt"] == "0"
        assert spy_data["leaked_db"] is None
        assert not Path(spy_data["askpass"]).exists()
        argv = spy_data["argv"]
        assert "protocol.ext.allow=never" in argv
        assert "http.followRedirects=false" in argv
        assert "core.hooksPath=/dev/null" in argv
        assert "core.fsmonitor=false" in argv
        assert "protocol.file.allow=never" in argv

        # Secret redaction on git error
        gh_repo = await state_store.create_repo(
            forge="github", slug="acme/fail-token", token_env="GITHUB_TOKEN", enabled=False
        )
        with pytest.raises(MirrorCacheError) as exc_info:
            sec_cache.ls_remote_head(gh_repo)
        assert secret_val not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

        # 3. Leader-elected concurrent RepoPoller with jitter and exponential failure backoff
        metrics = IndexerMetrics()
        active_calls = 0
        max_seen_concurrency = 0
        orig_ls_remote_heads = cache.ls_remote_heads

        def _instrumented_ls_remote_heads(
            repo: RepoRecord,
            *,
            timeout: int = 30,
            credential_profile: Any = None,
        ) -> dict[str, str]:
            nonlocal active_calls, max_seen_concurrency
            active_calls += 1
            max_seen_concurrency = max(max_seen_concurrency, active_calls)
            try:
                time.sleep(0.03)
                return orig_ls_remote_heads(repo, timeout=timeout, credential_profile=credential_profile)
            finally:
                active_calls -= 1

        cache.ls_remote_heads = _instrumented_ls_remote_heads

        poller = RepoPoller(
            state_store=state_store,
            mirror_cache=cache,
            metrics=metrics,
            poll_concurrency=2,
            jitter_fraction=0.15,
            clock=lambda: now_holder[0],
            rng=random.Random(42),
        )

        # Leader election: when another replica holds POLLER_LEADER_LOCK_KEY, poller skips cleanly
        async with state_store.leader_lock(POLLER_LEADER_LOCK_KEY) as acquired:
            assert acquired is True
            non_leader_res = await poller.poll_once()
            assert non_leader_res.acquired_lock is False
            assert non_leader_res.checked == 0

        # First real poll cycle: r1, r2, r3 enqueued; r_bad fails with backoff; concurrency bounded <= 2
        res1 = await poller.poll_once()
        assert res1.acquired_lock is True
        assert set(res1.enqueued_repo_ids) == {r1.id, r2.id, r3.id}
        assert res1.failed_repo_ids == (r_bad.id,)
        assert max_seen_concurrency <= 2

        # Verify jitter applied: next_poll_at in [now + 120s, now + 138s]
        updated_r1 = await state_store.get_repo(r1.id)
        assert updated_r1 is not None and updated_r1.next_poll_at is not None
        delta1 = (updated_r1.next_poll_at - now_holder[0]).total_seconds()
        assert 120.0 <= delta1 <= 138.0
        assert updated_r1.last_remote_sha == s1[-1]

        # Verify exponential backoff on failing repo
        bad_after_1 = await state_store.get_repo(r_bad.id)
        assert bad_after_1 is not None and bad_after_1.poll_failure_count == 1
        assert bad_after_1.next_poll_at is not None
        backoff_1 = (bad_after_1.next_poll_at - now_holder[0]).total_seconds()
        assert backoff_1 >= 240.0

        # Advance clock past r1's next_poll_at without advancing HEAD -> unchanged, NO new job enqueued!
        jobs_before = await state_store.list_jobs(repo_id=r1.id)
        assert len(jobs_before) == 1
        now_holder[0] += timedelta(seconds=150)
        res2 = await poller.poll_once()
        assert res2.acquired_lock is True
        assert r1.id in res2.unchanged_repo_ids
        assert r1.id not in res2.enqueued_repo_ids
        assert len(await state_store.list_jobs(repo_id=r1.id)) == 1

        # Advance clock past r_bad's backoff -> second failure doubles backoff!
        now_holder[0] = bad_after_1.next_poll_at + timedelta(seconds=1)
        await poller.poll_once()
        bad_after_2 = await state_store.get_repo(r_bad.id)
        assert bad_after_2 is not None and bad_after_2.poll_failure_count == 2
        assert bad_after_2.next_poll_at is not None
        backoff_2 = (bad_after_2.next_poll_at - now_holder[0]).total_seconds()
        assert backoff_2 >= 480.0

        # Push a new commit to o1 -> poller detects HEAD advance and coalesces into queued job!
        work1 = origins_dir / "repo-one-work"
        (work1 / "new_file.txt").write_text("advanced\n", encoding="utf-8")
        _run_git(["add", "."], cwd=work1)
        _run_git(["commit", "-m", "advance head"], cwd=work1)
        new_head = _run_git(["rev-parse", "HEAD"], cwd=work1)
        _run_git(["push", "origin", "main"], cwd=work1)

        r1_state = await state_store.get_repo(r1.id)
        assert r1_state is not None and r1_state.next_poll_at is not None
        now_holder[0] = max(now_holder[0], r1_state.next_poll_at + timedelta(seconds=1))
        res3 = await poller.poll_once()
        assert r1.id in res3.enqueued_repo_ids
        jobs_after = await state_store.list_jobs(repo_id=r1.id)
        # Coalesced into the single queued job with the new HEAD SHA!
        assert len(jobs_after) == 1
        assert jobs_after[0].requested_sha == new_head

    asyncio.run(_run())
    # 4. Multi-branch tracked_branches glob polling, legacy last_remote_sha fallback, and is_branch_head tracking
    _assert_multibranch_poller_upgrade_fallback_and_mirror_branch_head(tmp_path / "multibranch")


def test_mirror_cache_and_poller_edge_cases(tmp_path: Path) -> None:
    """Cover SSRF clone validation, restart mirror scanning, shallow SHA fallback, disabled poll, and run_forever."""

    async def _run() -> None:
        state_store = _new_fake_store()
        origins_dir = tmp_path / "origins"
        o1, shas = _create_bare_repo(origins_dir, "deep", payload_kb=4, commits=3)

        r_deep = await state_store.create_repo(forge="bare_git", slug="org/deep", clone_url=str(o1))
        r_no_url = await state_store.create_repo(forge="bare_git", slug="org/no-url", clone_url=None, enabled=False)
        r_file = await state_store.create_repo(
            forge="bare_git", slug="org/file-url", clone_url="file:///etc/passwd", enabled=False
        )
        r_meta = await state_store.create_repo(
            forge="github", slug="org/meta", clone_url="http://169.254.169.254/latest.git", enabled=False
        )
        r_missing_tok = await state_store.create_repo(
            forge="github", slug="org/missing-tok", token_env="MISSING_CUSTOM_TOKEN", enabled=False
        )
        r_disabled_poll = await state_store.create_repo(
            forge="bare_git", slug="org/no-poll", clone_url=str(o1), poll_interval_seconds=0
        )
        r_missing_branch = await state_store.create_repo(
            forge="bare_git", slug="org/bad-branch", default_branch="nonexistent", clone_url=str(o1)
        )

        # Validation failures
        with pytest.raises(MirrorCacheError, match="no clone_url"):
            resolve_repo_clone_source(r_no_url)
        with pytest.raises(MirrorCacheError, match="Blocked clone URL"):
            resolve_repo_clone_source(r_file, allow_local_paths=True)
        with pytest.raises(MirrorCacheError, match="Blocked clone URL"):
            resolve_repo_clone_source(r_meta)
        with pytest.raises(MirrorCacheError, match="Invalid Git commit SHA"):
            validate_commit_sha("not-a-sha!")

        cache = MirrorCache(tmp_path / "work", allow_local_paths=True, host_env={"PATH": os.environ.get("PATH", "")})
        with pytest.raises(MirrorCacheError, match="Credential resolution failed"):
            cache.ls_remote_head(r_missing_tok)

        # Shallow fetch depth=1 then request oldest commit (shas[0]) -> exercises --depth 1 fallback fetch
        _, resolved_old, is_head, _ = cache.sync_mirror(r_deep, requested_sha=shas[0], history_depth=1)
        assert resolved_old == shas[0]
        assert is_head is False

        # Re-instantiating MirrorCache scans existing mirrors on disk
        cache_restarted = MirrorCache(tmp_path / "work", allow_local_paths=True)
        assert r_deep.id in cache_restarted.cached_repo_ids()

        # M12: list_repos_due_for_poll excludes poll_interval_seconds=0 so disabled repos never starve active repos!
        poller = RepoPoller(state_store=state_store, mirror_cache=cache_restarted, poll_concurrency=2)
        res = await poller.poll_once()
        assert r_disabled_poll.id not in res.enqueued_repo_ids
        assert r_disabled_poll.id not in res.failed_repo_ids
        assert r_missing_branch.id in res.failed_repo_ids

        # Defensive guard in _poll_single_repo still returns ("disabled", repo_id) if called directly
        status_dis, rid_dis = await poller._poll_single_repo(
            r_disabled_poll,
            default_interval_seconds=300,
            semaphore=asyncio.Semaphore(1),
        )
        assert (status_dis, rid_dis) == ("disabled", r_disabled_poll.id)

        # run_forever exits cleanly when stop_event is set
        stop_event = asyncio.Event()
        task = asyncio.create_task(poller.run_forever(stop_event, tick_seconds=0.05))
        await asyncio.sleep(0.08)
        stop_event.set()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(_run())


def _assert_multibranch_poller_upgrade_fallback_and_mirror_branch_head(tmp_path: Path) -> None:
    """Shared assertions: RepoPoller ls-remote --heads glob matching, legacy last_remote_sha fallback, and is_branch_head."""

    async def _run() -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        origins_dir = tmp_path / "origins"
        origin, main_shas = _create_bare_repo(origins_dir, "multi", payload_kb=4, commits=2)
        work = origins_dir / "multi-src" if (origins_dir / "multi-src").exists() else origins_dir / "multi-work"

        def _commit_branch(branch: str, filename: str) -> str:
            _run_git(["checkout", "-B", branch], cwd=work)
            (work / filename).write_text(f"{branch}\n", encoding="utf-8")
            _run_git(["add", filename], cwd=work)
            _run_git(["commit", "-m", f"update {branch}"], cwd=work)
            sha = _run_git(["rev-parse", "HEAD"], cwd=work)
            _run_git(["push", "origin", branch], cwd=work)
            return sha

        rel2_sha = _commit_branch("release/2.x", "rel2.txt")
        _commit_branch("release/3.x/hotfix", "hotfix.txt")
        _commit_branch("Release/2.x", "wrong_case.txt")
        _commit_branch("feature/demo", "feat.txt")

        now_holder = [datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)]
        state_store = _new_fake_store(clock=lambda: now_holder[0])
        await state_store.update_server_settings(default_poll_interval_seconds=60)
        repo = await state_store.create_repo(
            forge="bare_git",
            slug="org/multi",
            default_branch="main",
            tracked_branches=["main", "release/*"],
            clone_url=str(origin),
        )
        # Simulate pre-upgrade poll state: last_remote_sha == main HEAD, empty branch_heads
        await state_store.record_repo_poll_result(
            repo.id,
            next_poll_at=now_holder[0] - timedelta(seconds=1),
            last_remote_sha=main_shas[-1],
            branch_heads={},
            failed=False,
            polled_at=now_holder[0] - timedelta(seconds=61),
        )

        cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        heads = cache.ls_remote_heads(repo)
        assert heads["main"] == main_shas[-1]
        assert heads["release/2.x"] == rel2_sha
        assert "release/3.x/hotfix" in heads

        poller = RepoPoller(
            state_store=state_store,
            mirror_cache=cache,
            poll_concurrency=2,
            jitter_fraction=0.0,
            clock=lambda: now_holder[0],
        )
        res1 = await poller.poll_once()
        assert res1.acquired_lock is True
        assert repo.id in res1.enqueued_repo_ids

        # Legacy last_remote_sha prevented re-enqueueing 'main'; ONLY 'release/2.x' was enqueued!
        jobs_1 = await state_store.list_jobs(repo_id=repo.id)
        assert [(j.branch, j.requested_sha) for j in jobs_1] == [("release/2.x", rel2_sha)]
        polled_repo = await state_store.get_repo(repo.id)
        assert polled_repo is not None
        assert polled_repo.branch_heads == {"main": main_shas[-1], "release/2.x": rel2_sha}
        assert polled_repo.last_remote_sha == main_shas[-1]

        # Advance release/2.x only -> main stays untouched, release/2.x updates its queued job
        rel2_sha_2 = _commit_branch("release/2.x", "rel2_v2.txt")
        now_holder[0] += timedelta(seconds=61)
        res2 = await poller.poll_once()
        assert repo.id in res2.enqueued_repo_ids
        jobs_2 = await state_store.list_jobs(repo_id=repo.id)
        assert [(j.branch, j.requested_sha) for j in jobs_2] == [("release/2.x", rel2_sha_2)]

        # MirrorCache acquire_worktree sets is_default_head=False, is_branch_head=True on release/2.x tip
        with cache.acquire_worktree(repo, branch="release/2.x") as wt_rel:
            assert wt_rel.branch == "release/2.x"
            assert wt_rel.commit_sha == rel2_sha_2
            assert wt_rel.is_default_head is False
            assert wt_rel.is_branch_head is True
        # Historical commit on release/2.x sets is_branch_head=False
        with cache.acquire_worktree(repo, branch="release/2.x", requested_sha=main_shas[0]) as wt_old:
            assert wt_old.is_default_head is False
            assert wt_old.is_branch_head is False

    asyncio.run(_run())


def test_multibranch_poller_upgrade_fallback_and_mirror_branch_head(tmp_path: Path) -> None:
    """RepoPoller discovers matching refs via ls-remote --heads, honors legacy last_remote_sha fallback, and MirrorCache tracks is_branch_head."""
    _assert_multibranch_poller_upgrade_fallback_and_mirror_branch_head(tmp_path)


def test_mirror_df_conflict_safety_and_ls_remote_tab_parsing(tmp_path: Path) -> None:
    """MirrorCache uses flat per-job scratch refs (refs/eidos/job-...) so replacing branch 'release' with 'release/2.x' never causes a Git D/F conflict."""
    origins_dir = tmp_path / "origins"
    origin, _ = _create_bare_repo(origins_dir, "df-repo", payload_kb=4, commits=1)
    work = origins_dir / "df-repo-work"

    # Push branch 'release' first and sync it into bare mirror
    _run_git(["checkout", "-B", "release"], cwd=work)
    (work / "r1.txt").write_text("v1\n", encoding="utf-8")
    _run_git(["add", "r1.txt"], cwd=work)
    _run_git(["commit", "-m", "release"], cwd=work)
    sha_rel = _run_git(["rev-parse", "HEAD"], cwd=work)
    _run_git(["push", "origin", "release"], cwd=work)

    state_store = _new_fake_store()
    repo = asyncio.run(
        state_store.create_repo(
            forge="bare_git",
            slug="org/df-repo",
            default_branch="main",
            tracked_branches=["main", "release", "release/*"],
            clone_url=str(origin),
        )
    )
    cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
    _, resolved_1, is_head_1, _ = cache.sync_mirror(repo, branch="release")
    assert resolved_1 == sha_rel and is_head_1 is True

    # Delete 'release' on origin and create 'release/2.x' (classic Git D/F conflict if bare mirror writes refs/heads/release!)
    _run_git(["push", "origin", ":refs/heads/release"], cwd=work)
    _run_git(["checkout", "main"], cwd=work)
    _run_git(["branch", "-D", "release"], cwd=work)
    _run_git(["checkout", "-B", "release/2.x"], cwd=work)
    (work / "r2.txt").write_text("v2\n", encoding="utf-8")
    _run_git(["add", "r2.txt"], cwd=work)
    _run_git(["commit", "-m", "release/2.x"], cwd=work)
    sha_rel2 = _run_git(["rev-parse", "HEAD"], cwd=work)
    _run_git(["push", "origin", "release/2.x"], cwd=work)

    # Syncing 'release/2.x' on the EXACT SAME bare mirror must succeed cleanly!
    with cache.acquire_worktree(repo, branch="release/2.x") as wt:
        assert wt.commit_sha == sha_rel2
        assert wt.is_branch_head is True
        assert (wt.worktree_path / "r2.txt").read_text(encoding="utf-8") == "v2\n"

    # Tab-only parsing in ls_remote_heads ignores malformed non-tab lines and keeps valid refs
    spy_git = tmp_path / "spy-ls-remote"
    spy_git.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            print("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\trefs/heads/main")
            print("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb refs/heads/space-separated-bad")
            print("cccccccccccccccccccccccccccccccccccccccc\\trefs/heads/café")
            print("dddddddddddddddddddddddddddddddddddddddd\\trefs/heads/release/2.x")
            """
        ),
        encoding="utf-8",
    )
    os.chmod(spy_git, 0o755)
    tab_cache = MirrorCache(tmp_path / "tab-work", git_binary=str(spy_git), allow_local_paths=True)
    heads = tab_cache.ls_remote_heads(repo)
    assert "main" in heads
    assert "release/2.x" in heads
    assert "space-separated-bad" not in heads


def test_poller_branch_cap_zero_match_glob_stale_pruning_and_batch_lookup(tmp_path: Path) -> None:
    """Verify max_matched_branches_per_repo cap, 0-match glob unchanged, stale branch snapshot pruning, and zero N+1 queries."""
    from factory_core.db.types import SnapshotCreate
    from factory_core.storage import FilesystemSnapshotStore

    async def _run() -> None:
        origins_dir = tmp_path / "origins"
        origin, main_shas = _create_bare_repo(origins_dir, "cap-repo", payload_kb=4, commits=1)
        work = origins_dir / "cap-repo-work"

        branch_shas: dict[str, str] = {"main": main_shas[-1]}
        for br in ("release/1.x", "release/2.x", "release/3.x", "release/4.x"):
            _run_git(["checkout", "-B", br], cwd=work)
            (work / f"{br.replace('/', '_')}.txt").write_text(br, encoding="utf-8")
            _run_git(["add", "."], cwd=work)
            _run_git(["commit", "-m", br], cwd=work)
            branch_shas[br] = _run_git(["rev-parse", "HEAD"], cwd=work)
            _run_git(["push", "origin", br], cwd=work)

        now_holder = [datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)]
        base_store = _new_fake_store(clock=lambda: now_holder[0])
        single_latest_calls = 0
        orig_get_latest = base_store.get_latest_snapshot

        async def _counting_get_latest(repo_id: int, *, branch: str | None = None):
            nonlocal single_latest_calls
            single_latest_calls += 1
            return await orig_get_latest(repo_id, branch=branch)

        base_store.get_latest_snapshot = _counting_get_latest  # type: ignore[method-assign]
        await base_store.update_server_settings(default_poll_interval_seconds=60)
        snap_store = FilesystemSnapshotStore(tmp_path / "snaps")

        # 1. Repo with glob matching 5 branches (main + 4 release/*) capped at 3 -> keeps 'main' + first 2 sorted!
        repo_cap = await base_store.create_repo(
            forge="bare_git",
            slug="org/cap-repo",
            default_branch="main",
            tracked_branches=["main", "release/*"],
            clone_url=str(origin),
        )
        # 2. Repo with glob-only pattern matching ZERO branches -> MUST record unchanged (NOT failed/backed off!)
        repo_zero = await base_store.create_repo(
            forge="bare_git",
            slug="org/zero-glob",
            default_branch="main",
            tracked_branches=["hotfix/*"],
            clone_url=str(origin),
        )
        # Seed pre-existing last_remote_sha on repo_zero to verify untracked default_branch clears it!
        await base_store.record_repo_poll_result(
            repo_zero.id,
            next_poll_at=now_holder[0] - timedelta(seconds=1),
            last_remote_sha=main_shas[-1],
            branch_heads={"main": main_shas[-1]},
            failed=False,
        )

        # Seed snapshots on repo_cap for:
        # - 'release/deleted' (deleted on remote -> MUST be pruned!)
        # - 'release/4.x' (exists on remote, skipped only due to cap -> MUST NOT be pruned!)
        # - 'main' (exists and matched -> MUST NOT be pruned!)
        for br, sha, key_tag in (
            ("main", main_shas[-1], "main"),
            ("release/4.x", branch_shas["release/4.x"], "rel4"),
            ("release/deleted", "d" * 40, "reldel"),
        ):
            zkey = f"snapshots/repo-{repo_cap.id}/{key_tag}.zst"
            gkey = f"snapshots/repo-{repo_cap.id}/{key_tag}.gz"
            await snap_store.put_object_bytes(zkey, b"z")
            await snap_store.put_object_bytes(gkey, b"g")
            await base_store.commit_snapshot(
                SnapshotCreate(
                    repo_id=repo_cap.id,
                    commit_sha=sha,
                    branch=br,
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256="1" * 64,
                    uncompressed_bytes=1,
                    zstd_object_key=zkey,
                    zstd_sha256="1" * 64,
                    zstd_bytes=1,
                    gzip_object_key=gkey,
                    gzip_sha256="1" * 64,
                    gzip_bytes=1,
                ),
                update_latest=True,
            )

        cache = MirrorCache(tmp_path / "work", allow_local_paths=True)
        metrics = IndexerMetrics()
        poller = RepoPoller(
            state_store=base_store,
            mirror_cache=cache,
            snapshot_store=snap_store,
            metrics=metrics,
            poll_concurrency=2,
            jitter_fraction=0.0,
            max_matched_branches_per_repo=3,
            clock=lambda: now_holder[0],
        )

        res1 = await poller.poll_once()
        assert repo_cap.id in res1.enqueued_repo_ids
        assert repo_zero.id in res1.unchanged_repo_ids
        assert repo_zero.id not in res1.failed_repo_ids

        # Zero N+1 get_latest_snapshot calls!
        assert single_latest_calls == 0

        # Capped to 3 branches: 'main' preserved + 'release/1.x', 'release/2.x' (2 dropped -> metric incremented by 2)
        cap_state = await base_store.get_repo(repo_cap.id)
        assert cap_state is not None
        assert sorted(cap_state.branch_heads.keys()) == ["main", "release/1.x", "release/2.x"]
        assert "indexer_poller_branches_capped_total 2" in metrics.registry.render_prometheus()

        # 'release/deleted' DB snapshot was pruned while S3 objects stay intact during the M11 grace window!
        # 'release/4.x' (capped) and 'main' survived intact!
        remaining_snaps = await base_store.get_branch_latest_snapshots_for_repo(repo_cap.id)
        assert set(remaining_snaps.keys()) == {"main", "release/4.x"}
        assert (snap_store.root_dir / f"snapshots/repo-{repo_cap.id}/reldel.zst").exists()
        assert (snap_store.root_dir / f"snapshots/repo-{repo_cap.id}/rel4.zst").exists()

        # H8 + M38: stale-branch portal prefix deletion via shared delete_pruned_snapshot_keys (immediate_storage_delete=True)
        stale_portal_prefix = f"portals/repo-{repo_cap.id}/{'e' * 40}-deadbeef01234567"
        stale_portal_index = f"{stale_portal_prefix}/index.html"
        stale_portal_asset = f"{stale_portal_prefix}/assets/app-12345678.js"
        stale_zkey = f"snapshots/repo-{repo_cap.id}/staleportal.zst"
        stale_gkey = f"snapshots/repo-{repo_cap.id}/staleportal.gz"
        await snap_store.put_object_bytes(stale_zkey, b"z")
        await snap_store.put_object_bytes(stale_gkey, b"g")
        await snap_store.put_object_bytes(stale_portal_index, b"<html>stale</html>")
        await snap_store.put_object_bytes(stale_portal_asset, b"console.log(1);")
        await base_store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo_cap.id,
                commit_sha="e" * 40,
                branch="release/stale-portal",
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256="2" * 64,
                uncompressed_bytes=1,
                zstd_object_key=stale_zkey,
                zstd_sha256="2" * 64,
                zstd_bytes=1,
                gzip_object_key=stale_gkey,
                gzip_sha256="2" * 64,
                gzip_bytes=1,
                portal_prefix=stale_portal_prefix,
                portal_built_at=now_holder[0],
            ),
            update_latest=True,
        )
        now_holder[0] += timedelta(seconds=120)
        poller_imm = RepoPoller(
            state_store=base_store,
            mirror_cache=cache,
            snapshot_store=snap_store,
            metrics=metrics,
            poll_concurrency=2,
            jitter_fraction=0.0,
            max_matched_branches_per_repo=3,
            immediate_storage_delete=True,
            clock=lambda: now_holder[0],
        )
        await poller_imm.poll_once()
        assert await snap_store.head_object(stale_zkey) is None
        assert await snap_store.head_object(stale_gkey) is None
        assert await snap_store.head_object(stale_portal_index) is None
        assert await snap_store.head_object(stale_portal_asset) is None
        assert (snap_store.root_dir / f"snapshots/repo-{repo_cap.id}/rel4.zst").exists()

        # repo_zero cleared stale last_remote_sha, stayed healthy (poll_failure_count == 0), branch_heads == {}
        zero_state = await base_store.get_repo(repo_zero.id)
        assert zero_state is not None
        assert zero_state.poll_failure_count == 0
        assert zero_state.last_remote_sha is None
        assert zero_state.branch_heads == {}

        # Invalid max_matched_branches_per_repo raises ValueError
        with pytest.raises(ValueError, match="max_matched_branches_per_repo"):
            RepoPoller(state_store=base_store, mirror_cache=cache, max_matched_branches_per_repo=0)

    asyncio.run(_run())


def test_mirror_cache_and_poller_credential_profiles(tmp_path: Path) -> None:
    """Verify MirrorCache, IncrementalSnapshotBuilder, and RepoPoller resolve credential profiles and fail closed."""
    import subprocess

    from factory_core.db.types import ForgeCredentialRecord
    from factory_core.storage import FilesystemSnapshotStore
    from worker_indexer.services.builder import IncrementalSnapshotBuilder, SnapshotBuildError
    from worker_indexer.services.github_app import GitHubAppTokenManager
    from worker_indexer.services.mirror_cache import MirrorCacheError

    key_path = tmp_path / "app.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key_path)],
        check=True,
        capture_output=True,
    )
    pem_text = key_path.read_text(encoding="utf-8")

    # 1. MirrorCache normalizes GHES profile api_base_url (appends /api/v3) & rejects mismatched/missing profiles
    now = datetime(2027, 1, 2, 0, 0, 0, tzinfo=UTC)
    called_urls: list[str] = []

    def _tok_handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        return httpx.Response(
            201,
            json={
                "token": "ghs_profile_tok_999",
                "expires_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
            },
        )

    import httpx

    env = {"GH_APP_KEY": pem_text, "GL_PAT": "glpat_ok_123"}
    tok_mgr = GitHubAppTokenManager(
        http_client=httpx.Client(transport=httpx.MockTransport(_tok_handler)),
        allowed_secret_envs=frozenset(env.keys()),
        host_env=env,
        clock=lambda: now,
    )
    try:
        cache = MirrorCache(
            tmp_path / "work",
            allowed_secret_envs=frozenset(env.keys()),
            host_env=env,
            github_app_token_manager=tok_mgr,
        )
        gh_prof = ForgeCredentialRecord(
            id=1,
            name="ghe-app",
            forge="github",
            auth_kind="github_app",
            api_base_url="https://ghe.acme.example",
            github_app_id=55,
            github_app_installation_id=66,
            github_app_private_key_env="GH_APP_KEY",
        )
        gl_prof = ForgeCredentialRecord(
            id=2,
            name="gl-pat",
            forge="gitlab",
            auth_kind="pat",
            token_env="GL_PAT",
        )
        gh_repo = RepoRecord(
            id=10,
            forge="github",
            slug="acme/ghe-repo",
            default_branch="main",
            clone_url="https://ghe.acme.example/acme/ghe-repo.git",
            token_env=None,
            webhook_secret_env=None,
            enabled=True,
            index_enabled=True,
            history_depth=None,
            max_snapshots=None,
            poll_interval_seconds=None,
            credential_profile_id=1,
        )
        token, app_cfg, api_base, from_cache = cache._resolve_repo_credentials(
            gh_repo,
            remote_fetch=True,
            is_local_source=False,
            credential_profile=gh_prof,
        )
        assert token == "ghs_profile_tok_999"
        assert app_cfg is not None and app_cfg.app_id == 55
        assert api_base == "https://ghe.acme.example/api/v3"
        assert from_cache is False

        # Missing profile and mismatched forge fail closed
        with pytest.raises(MirrorCacheError, match="could not be resolved"):
            cache._resolve_repo_credentials(
                gh_repo,
                remote_fetch=True,
                is_local_source=False,
                credential_profile=None,
            )
        from dataclasses import replace as _replace

        gh_repo_mismatch = _replace(gh_repo, credential_profile_id=gl_prof.id)
        with pytest.raises(MirrorCacheError, match="does not match"):
            cache._resolve_repo_credentials(
                gh_repo_mismatch,
                remote_fetch=True,
                is_local_source=False,
                credential_profile=gl_prof,
            )

        async def _run() -> None:
            store = _new_fake_store(clock=lambda: now)
            store.add_forge_credential(gl_prof)
            repo_missing = await store.create_repo(
                forge="github",
                slug="acme/missing-prof",
                clone_url="https://github.com/acme/missing-prof.git",
            )
            # Attach dangling credential_profile_id directly in fake store
            from dataclasses import replace

            store._repos[repo_missing.id] = replace(repo_missing, credential_profile_id=404)

            repo_mismatch = await store.create_repo(
                forge="github",
                slug="acme/mismatch-prof",
                clone_url="https://github.com/acme/mismatch-prof.git",
            )
            store._repos[repo_mismatch.id] = replace(repo_mismatch, credential_profile_id=gl_prof.id)

            # RepoPoller batch-loads profiles and records poll failures with backoff on missing/mismatched profiles
            poller = RepoPoller(
                state_store=store,
                mirror_cache=cache,
                jitter_fraction=0.0,
                clock=lambda: now,
            )
            res = await poller.poll_once()
            assert set(res.failed_repo_ids) == {repo_missing.id, repo_mismatch.id}
            missing_after = await store.get_repo(repo_missing.id)
            mismatch_after = await store.get_repo(repo_mismatch.id)
            assert missing_after is not None and missing_after.poll_failure_count == 1
            assert mismatch_after is not None and mismatch_after.poll_failure_count == 1

            # IncrementalSnapshotBuilder fails closed on missing profile too
            builder = IncrementalSnapshotBuilder(
                state_store=store,
                snapshot_store=FilesystemSnapshotStore(tmp_path / "snaps"),
                mirror_cache=cache,
            )
            with pytest.raises(SnapshotBuildError, match="404"):
                await builder.build_artifacts(
                    missing_after,
                    export_dir=tmp_path / "exp",
                )

        asyncio.run(_run())
    finally:
        tok_mgr.close()


def test_mirror_cache_h7_h10_m12_m16_lwrk4_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify H7 (startup orphan sweep, atomic staging init, failed-fetch LRU tracking, corrupt-pack/lock quarantine),
    H10 (unique per-job scratch refs cleaned up in finally & per-repo locks), M12 (polling-disabled repos never starve
    active repos), M16 (GIT_CONFIG_GLOBAL/NOSYSTEM, core.symlinks=false, process-group kill on timeout), and L-WORKER-4
    (evict_lru_if_needed runs recursive scan/rmtree outside self._lock).
    """
    import signal

    origins_dir = tmp_path / "origins"
    origin, shas = _create_bare_repo(origins_dir, "hardened", payload_kb=16, commits=2)

    # 1. H7: Startup sweeps orphan worktrees/, tmp/, .init-repo-*, .corrupt-repo-*, and headless repo-*.git dirs
    work_dir = tmp_path / "work"
    (work_dir / "worktrees" / "orphan-wt").mkdir(parents=True)
    (work_dir / "worktrees" / "orphan-wt" / "file.txt").write_text("stale", encoding="utf-8")
    (work_dir / "tmp" / "eidos-askpass-stale").mkdir(parents=True)
    (work_dir / "mirrors" / ".init-repo-99-abc").mkdir(parents=True)
    (work_dir / "mirrors" / "repo-88.git").mkdir(parents=True)  # headless partial mirror!

    cache = MirrorCache(work_dir, max_mirror_disk_mb=64, allow_local_paths=True)
    assert list(cache.worktrees_dir.iterdir()) == []
    assert list(cache.tmp_dir.iterdir()) == []
    assert not (cache.mirrors_dir / ".init-repo-99-abc").exists()
    assert not (cache.mirrors_dir / "repo-88.git").exists()

    # 2. H10: Unique per-job scratch ref `refs/eidos/job-{job_id}` cleaned up in finally!
    store = _new_fake_store()
    repo = asyncio.run(store.create_repo(forge="bare_git", slug="org/hardened", clone_url=str(origin)))
    mirror, resolved_sha, is_head, _ = cache.sync_mirror(repo, job_id=777)
    assert resolved_sha == shas[-1] and is_head is True
    refs_out = _run_git(["for-each-ref", "refs/eidos/"], cwd=mirror)
    assert refs_out == "", f"Expected per-job scratch ref cleaned up, found: {refs_out!r}"

    # Invalid job_id rejected cleanly
    with pytest.raises(MirrorCacheError, match="Invalid job_id"):
        cache.sync_mirror(repo, job_id="../evil")

    # 3. H7: Stale lockfile & corrupt packfile auto-quarantine and re-clone cleanly!
    (mirror / "config.lock").write_text("stale-lock", encoding="utf-8")
    mirror_after_lock, sha_after_lock, _, _ = cache.sync_mirror(repo, job_id=778)
    assert sha_after_lock == shas[-1]
    assert not (mirror_after_lock / "config.lock").exists()
    assert not any(p.name.startswith(".corrupt-") for p in cache.mirrors_dir.iterdir())

    # Corrupt HEAD inside bare mirror -> auto-quarantine & clean re-clone!
    (mirror_after_lock / "HEAD").write_text("corrupt-not-a-ref\n", encoding="utf-8")
    _, sha_after_corrupt, _, _ = cache.sync_mirror(repo, job_id=779)
    assert sha_after_corrupt == shas[-1]

    # 4. H7: Atomic staging init leaves zero partial mirror dirs if `git init` fails; failed initial fetch tracked in LRU!
    bad_origin_repo = asyncio.run(
        store.create_repo(forge="bare_git", slug="org/bad-fetch", clone_url=str(tmp_path / "does-not-exist.git"))
    )
    with pytest.raises(MirrorCacheError):
        cache.sync_mirror(bad_origin_repo, job_id=780)
    assert bad_origin_repo.id in cache.cached_repo_ids()
    assert cache.total_mirror_disk_bytes() > 0

    # 5. M16: GIT_CONFIG_GLOBAL=/dev/null, GIT_CONFIG_NOSYSTEM=1, core.symlinks=false, AND killpg on timeout!
    env_log = tmp_path / "git-env.json"
    child_pid_file = tmp_path / "grandchild.pid"
    spy_git = tmp_path / "spy-git-m16"
    spy_git.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import os, subprocess, sys, time
            from pathlib import Path
            import orjson

            Path({str(env_log)!r}).write_bytes(orjson.dumps({{
                "argv": sys.argv[1:],
                "GIT_CONFIG_GLOBAL": os.environ.get("GIT_CONFIG_GLOBAL"),
                "GIT_CONFIG_NOSYSTEM": os.environ.get("GIT_CONFIG_NOSYSTEM"),
                "GIT_TERMINAL_PROMPT": os.environ.get("GIT_TERMINAL_PROMPT"),
            }}))
            if "hang-pgroup" in " ".join(sys.argv[1:]):
                grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
                Path({str(child_pid_file)!r}).write_text(str(grandchild.pid), encoding="utf-8")
                time.sleep(30)
            print("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\trefs/heads/main")
            """
        ),
        encoding="utf-8",
    )
    os.chmod(spy_git, 0o755)
    m16_cache = MirrorCache(tmp_path / "m16-work", git_binary=str(spy_git), git_timeout_seconds=1)
    r_env = asyncio.run(store.create_repo(forge="github", slug="acme/env-check", enabled=False))
    assert m16_cache.ls_remote_head(r_env) == "a" * 40
    import orjson

    captured = orjson.loads(env_log.read_bytes())
    assert captured["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert captured["GIT_CONFIG_NOSYSTEM"] == "1"
    assert captured["GIT_TERMINAL_PROMPT"] == "0"
    assert "core.symlinks=false" in captured["argv"]

    r_hang = asyncio.run(store.create_repo(forge="github", slug="acme/hang-pgroup", enabled=False))
    with pytest.raises(MirrorCacheError, match="timed out"):
        m16_cache.ls_remote_head(r_hang, timeout=1)
    if child_pid_file.is_file():
        gc_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        # Give OS a moment to reap killed process group member; kill(pid, 0) must raise ProcessLookupError!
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
        assert not alive, f"Grandchild PID {gc_pid} survived git timeout (process group not killed!)"

    # 6. L-WORKER-4: evict_lru_if_needed measures disk usage & deletes OUTSIDE self._lock!
    lock_was_free_during_scan: list[bool] = []
    import worker_indexer.services.mirror_cache as mc_mod

    orig_dir_size = mc_mod._directory_size_bytes

    def _spy_dir_size(root: Path) -> int:
        acquired = cache._lock.acquire(blocking=False)
        if acquired:
            cache._lock.release()
        lock_was_free_during_scan.append(acquired)
        return orig_dir_size(root)

    monkeypatch.setattr(mc_mod, "_directory_size_bytes", _spy_dir_size)
    cache.evict_lru_if_needed()
    monkeypatch.undo()
    assert lock_was_free_during_scan and all(lock_was_free_during_scan)

    # 7. M12: Polling-disabled repos (poll_interval_seconds=0, next_poll_at=None) NEVER starve active repos even with batch_limit=1!
    async def _check_m12() -> None:
        m12_store = _new_fake_store()
        await m12_store.update_server_settings(default_poll_interval_seconds=60)
        for idx in range(5):
            await m12_store.create_repo(
                forge="bare_git",
                slug=f"org/disabled-{idx}",
                clone_url=str(origin),
                poll_interval_seconds=0,
            )
        active = await m12_store.create_repo(
            forge="bare_git",
            slug="org/active-one",
            clone_url=str(origin),
            poll_interval_seconds=60,
        )
        poller = RepoPoller(state_store=m12_store, mirror_cache=cache, batch_limit=1, jitter_fraction=0.0)
        res = await poller.poll_once()
        assert res.enqueued_repo_ids == (active.id,)

    asyncio.run(_check_m12())
