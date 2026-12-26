"""Tests for resolve_stage_agent snapshots, optional triage, independent reviewer routing, and lease-loss abort."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest

from factory_core.db import (
    AgentMcpBinding,
    InMemoryFactoryStateStore,
    build_factory_config_snapshot,
    seed_factory_defaults,
)
from factory_core.scheduler import LockManager, SpecIdAllocator
from worker import FactoryActivities, FactoryStageExecutor, StageRunOutput
from worker.services.artifacts import FilesystemPatchArtifactStore
from worker.services.sandboxes import clone_remote_repo_isolated


class _StubSandbox:
    def __init__(self, *, delay_seconds: float = 0.0) -> None:
        self.calls: list[dict[str, Any]] = []
        self._delay = delay_seconds

    async def run_stage(self, **kwargs: Any) -> StageRunOutput:
        self.calls.append(kwargs)
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        return StageRunOutput(exit_code=0, timed_out=False, patch_text="", stdout='{"approved": true, "reason": "ok"}')


def test_resolve_stage_agent_triage_and_reviewer_routing(tmp_path: Path) -> None:
    """Verify INV-RESOLVE-STAGE-AGENT-SNAPSHOT: snapshot version/MCPs, optional triage, independent reviewer, lease-loss cancel."""

    async def _run() -> None:
        store = InMemoryFactoryStateStore()
        await seed_factory_defaults(store)
        repo = await store.register_repo("acme/app", "github", default_branch="main")
        await store.upsert_provider("openai", api_key_env="OPENAI_API_KEY", max_concurrent_runs=5)
        await store.upsert_provider("anthropic", api_key_env="ANTHROPIC_API_KEY", max_concurrent_runs=3)
        mcp = await store.create_mcp_server(
            slug="docs",
            display_name="Docs",
            transport="streamable_http",
            url="https://docs.example.com/mcp",
            auth_header_name="Authorization",
            auth_token_env="DOCS_API_KEY",
            declared_tools=["search", "fetch"],
        )
        triage_ag = await store.create_agent_profile(
            slug="fast-triage",
            display_name="Fast Triage",
            role="triage",
            harness_name="opencode",
            provider_name="openai",
            model="gpt-5-mini",
            max_concurrent_runs=2,
            prompt_body="Triage briefly.",
            allowed_builtins=["read_file"],
            allowed_tool_kinds=["read"],
        )
        review_ag = await store.create_agent_profile(
            slug="sec-reviewer",
            display_name="Sec Reviewer",
            role="reviewer",
            harness_name="opencode",
            provider_name="anthropic",
            model="claude-sonnet-4-6",
            max_concurrent_runs=2,
            prompt_body="Audit security.",
            allowed_builtins=["read_file"],
            allowed_tool_kinds=["read"],
            mcps=[
                # Bind only search tool (fetch denied!)
                AgentMcpBinding(mcp_server_id=mcp.id, allowed_tools=("search",))
            ],
        )
        await store.create_allocation_rule(
            repo_id=repo.id,
            mode="planned",
            stage="review",
            domain_tag="auth",
            label_tag=None,
            priority=1,
            agent_profile_id=review_ag.id,
        )
        sandbox = _StubSandbox()
        cfg = build_factory_config_snapshot(
            settings=await store.get_factory_settings(),
            repos=[repo],
            providers=await store.list_providers(include_disabled=False),
        )
        executor = FactoryStageExecutor(
            config=cfg,
            repo_path=tmp_path,
            broker=cast(Any, object()),
            sandbox_runner=sandbox,
            artifact_store=FilesystemPatchArtifactStore(tmp_path / "artifacts"),
            state_store=store,
            worker_id="w-test",
        )
        acts = FactoryActivities(
            spec_allocator=SpecIdAllocator(store),
            lock_manager=LockManager(store),
            stage_executor=executor,
            state_store=store,
        )

        # Starter triage agent has no assigned model -> returns None (optional skip)
        assert await acts.resolve_stage_agent(repo.id, "planned", "triage", None, (), (), "openai", "gpt-5") is None

        # Explicit triage override resolves full versioned snapshot
        tri_spec = await acts.resolve_stage_agent(
            repo.id, "planned", "triage", None, (), [("triage", triage_ag.id)], "openai", "gpt-5"
        )
        assert tri_spec is not None and tri_spec.harness_name == "opencode" and tri_spec.agent_version == 1

        # Independent review resolves sec-reviewer on anthropic (never shadowed by openai build provider)
        rev_spec = await acts.resolve_stage_agent(repo.id, "planned", "review", "auth", (), (), "openai", "gpt-5")
        assert rev_spec is not None
        assert rev_spec.provider_name == "anthropic"
        assert rev_spec.model == "claude-sonnet-4-6"
        assert rev_spec.mcps[0].allowed_tools == ("search",)

        # Wrong-role override fails closed
        with pytest.raises(ValueError, match="expected 'builder'"):
            await acts.resolve_stage_agent(
                repo.id, "planned", "build", None, (), [("build", review_ag.id)], "openai", "gpt-5"
            )

        # Execute triage_ticket -> acquires/releases lease, records snapshot (no secret values!) in worker_runs
        await store.upsert_ticket(1, repo_id=repo.id, title="T1", body="desc", mode="planned")
        tri_res = await acts.triage_ticket(repo.id, 1, "T1", "desc", tri_spec)
        assert tri_res.ok is True
        assert await store.list_active_runtime_leases() == []
        assert store.worker_runs[-1].agent_profile_id == triage_ag.id
        assert store.worker_runs[-1].agent_version == 1
        assert store.worker_runs[-1].stage == "triage"
        assert sandbox.calls[-1]["harness_name"] == "opencode"

        # Lease loss mid-flight aborts running stage immediately
        slow_executor = FactoryStageExecutor(
            config=cfg,
            repo_path=tmp_path,
            broker=cast(Any, object()),
            sandbox_runner=_StubSandbox(delay_seconds=5.0),
            artifact_store=FilesystemPatchArtifactStore(tmp_path / "artifacts2"),
            state_store=store,
            worker_id="w-lost",
            lease_ttl_seconds=10,
        )
        # Monkeypatch heartbeat_runtime_lease to simulate lost/reclaimed lease immediately
        orig_hb = store.heartbeat_runtime_lease

        async def _fail_hb(lease_id: str, *, worker_id: str, ttl_seconds: int = 120) -> bool:
            return False

        store.heartbeat_runtime_lease = _fail_hb  # type: ignore[method-assign]
        try:
            with pytest.raises(RuntimeError, match="Runtime lease lost"):
                await slow_executor.triage_ticket(repo.id, 1, "T1", "desc", tri_spec)
        finally:
            store.heartbeat_runtime_lease = orig_hb  # type: ignore[method-assign]

    asyncio.run(_run())

    # SSRF guard on clone_remote_repo_isolated rejects metadata/loopback/creds/query/bad scheme
    from factory_core.contracts.mcp import validate_clone_url
    from worker.services import sandboxes as sandboxes_mod

    for bad_url in (
        "",
        "file:///etc/passwd",
        "ssh://github.com/acme/repo.git",
        "https://169.254.169.254/repo.git",
        "http://127.0.0.1/repo.git",
        "https://user:pass@github.com/acme/repo.git",
        "https://github.com/acme/repo.git?token=x",
        "https://github.com/acme/repo.git#frag",
        "https://10.0.0.5/repo.git",
        "https://0.0.0.0/repo.git",
        "https://[fe80::1]/repo.git",
        "https://100.64.0.1/repo.git",
        "https://168.63.129.16/repo.git",
        "https://[fec0::1]/repo.git",
        "https://[2001:0000:0808:0808:0000:0000:f5ff:fffe]/r.git",
    ):
        with pytest.raises(ValueError):
            clone_remote_repo_isolated(bad_url)

    for bad_loopback in (
        "http://[::ffff:127.0.0.1]/repo.git",
        "http://[2002:7f00:0001::]/repo.git",
        "http://[64:ff9b::7f00:1]/repo.git",
        "https://github.com/acme/repo.git ",
        "https://github.com/acme/repo\n.git",
        "https://github.com:99999/acme/repo.git",
        "https://exämple.com/acme/repo.git",
        "http://localhost.localdomain/acme/repo.git",
        "https://git.internal/acme/repo.git",
        "http://github.com/acme/repo.git",
    ):
        with pytest.raises(ValueError):
            validate_clone_url(bad_loopback, allow_loopback=True)
    with pytest.raises(ValueError):
        validate_clone_url(cast(Any, 123))
    assert validate_clone_url("http://localhost:3000/acme/repo.git", allow_loopback=True).startswith("http://localhost")
    assert (
        validate_clone_url("https://git.internal/acme/repo.git", allow_private_host=True)
        == "https://git.internal/acme/repo.git"
    )

    assert validate_clone_url("http://127.0.0.1:8080/repo.git", allow_loopback=True) == "http://127.0.0.1:8080/repo.git"
    assert validate_clone_url("https://10.1.2.3/repo.git", allow_private_host=True) == "https://10.1.2.3/repo.git"
    assert validate_clone_url("https://github.com/acme/repo.git/") == "https://github.com/acme/repo.git/"

    # Ephemeral 0o700 GIT_ASKPASS + origin removal + cleanup in finally
    recorded_cmds: list[tuple[list[str], dict[str, str]]] = []
    askpass_seen: list[tuple[Path, int]] = []
    orig_run = sandboxes_mod.subprocess.run

    def _fake_git_run(cmd: list[str], *, env: dict[str, str], **kwargs: Any) -> Any:
        recorded_cmds.append((list(cmd), dict(env)))
        if "clone" in cmd:
            ap = Path(env["GIT_ASKPASS"])
            askpass_seen.append((ap, ap.stat().st_mode & 0o777))
            Path(cmd[-1]).mkdir(parents=True, exist_ok=True)
        return type("_P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    sandboxes_mod.subprocess.run = cast(Any, _fake_git_run)
    try:
        cloned = clone_remote_repo_isolated(
            "https://github.com/acme/repo.git",
            base_ref="origin/main",
            token_env="GITHUB_TOKEN",
            host_env={"GITHUB_TOKEN": "ghs_secret_123"},
        )
        assert cloned.exists()
        assert len(askpass_seen) == 1
        assert askpass_seen[0][1] == 0o700
        assert not askpass_seen[0][0].exists()
        assert recorded_cmds[0][1]["EIDOS_GIT_TOKEN"] == "ghs_secret_123"
        assert "ghs_secret_123" not in " ".join(recorded_cmds[0][0])
        assert "http.followRedirects=false" in recorded_cmds[0][0]
        assert "protocol.http.allow=never" in recorded_cmds[0][0]
        assert recorded_cmds[1][0][-3:] == ["remote", "remove", "origin"]
        import shutil

        shutil.rmtree(cloned.parent, ignore_errors=True)

        # Control char in token fails closed and cleans up temp dir
        with pytest.raises(ValueError, match="control character"):
            clone_remote_repo_isolated(
                "https://github.com/acme/repo.git",
                token_env="GITHUB_TOKEN",
                host_env={"GITHUB_TOKEN": "bad\ntoken"},
            )
        # Unsafe base_ref fails closed
        with pytest.raises(ValueError, match="Unsafe base_ref"):
            clone_remote_repo_isolated("https://github.com/acme/repo.git", base_ref="../main")
    finally:
        sandboxes_mod.subprocess.run = orig_run

    # Dynamic multi-repo _repo_context (GitHub & GitLab) + execute_wave_merge fallback cleanup
    async def _run_dynamic() -> None:
        import tempfile

        from worker.services import executor as exec_mod

        store = InMemoryFactoryStateStore()
        await seed_factory_defaults(store)
        gh_repo = await store.register_repo(
            slug="acme/gh-app",
            forge="github",
            default_branch="main",
            clone_url="https://github.com/acme/gh-app.git",
            token_env="GITHUB_TOKEN",
            webhook_secret_env="GITHUB_WEBHOOK_SECRET",
            enabled=True,
        )
        gl_repo = await store.register_repo(
            slug="acme/gl-app",
            forge="gitlab",
            default_branch="develop",
            clone_url="https://gitlab.example.com/acme/gl-app.git",
            token_env="GITLAB_TOKEN",
            webhook_secret_env="GITLAB_WEBHOOK_TOKEN",
            enabled=True,
        )
        cfg = build_factory_config_snapshot(
            settings=await store.get_factory_settings(),
            repos=[gh_repo, gl_repo],
            providers=await store.list_providers(include_disabled=False),
        )
        dyn_exec = FactoryStageExecutor(
            config=cfg,
            sandbox_runner=_StubSandbox(),
            artifact_store=FilesystemPatchArtifactStore(tmp_path / "dyn-art"),
            state_store=store,
            worker_id="w-dyn",
            host_env={
                "GITHUB_TOKEN": "ghs_tok",
                "GITHUB_WEBHOOK_SECRET": "gh_wh",
                "GITLAB_TOKEN": "glpat_tok",
                "GITLAB_WEBHOOK_TOKEN": "gl_wh",
            },
        )
        created_dirs: list[Path] = []

        def _fake_clone(url: str, base_ref: str = "origin/main", **kwargs: Any) -> Path:
            td = Path(tempfile.mkdtemp(prefix="eidos-dyn-test-"))
            ws = td / "workspace"
            ws.mkdir()
            created_dirs.append(td)
            return ws

        orig_clone_exec = exec_mod.clone_remote_repo_isolated
        orig_clone_sb = sandboxes_mod.clone_remote_repo_isolated
        exec_mod.clone_remote_repo_isolated = cast(Any, _fake_clone)
        sandboxes_mod.clone_remote_repo_isolated = cast(Any, _fake_clone)
        try:
            async with dyn_exec._repo_context(gh_repo.id) as (rpath, broker, owner, name, ref):
                assert (
                    rpath.exists()
                    and broker.forge == "github"
                    and owner == "acme"
                    and name == "gh-app"
                    and ref == "HEAD"
                )
            async with dyn_exec._repo_context(gl_repo.id) as (rpath, broker, owner, name, ref):
                assert (
                    rpath.exists()
                    and broker.forge == "gitlab"
                    and owner == "acme"
                    and name == "gl-app"
                    and ref == "HEAD"
                )
            assert dyn_exec._target_base_branch(gl_repo.id) == "develop"
            assert all(not d.exists() for d in created_dirs)

            # Dynamic execute_wave_merge fallback keeps origin for fetch_remote=True, runs empty wave, and cleans temp clone
            seen_clone_kwargs: list[dict[str, Any]] = []

            def _capturing_clone(url: str, base_ref: str = "origin/main", **kwargs: Any) -> Path:
                seen_clone_kwargs.append({"url": url, "base_ref": base_ref, **kwargs})
                return _fake_clone(url, base_ref, **kwargs)

            sandboxes_mod.clone_remote_repo_isolated = cast(Any, _capturing_clone)
            acts = FactoryActivities(
                spec_allocator=SpecIdAllocator(store),
                lock_manager=LockManager(store),
                stage_executor=dyn_exec,
                state_store=store,
            )
            outcome = await acts.execute_wave_merge(gh_repo.id, gh_repo.slug, "eidos/wave", [], False, None)
            assert outcome.state == "empty"
            assert seen_clone_kwargs and seen_clone_kwargs[-1]["keep_origin"] is True
            assert all(not d.exists() for d in created_dirs)

            # Explicit reviewer_provider overrides catch-all starter default-reviewer only when prefer_fallback_provider=True
            await store.upsert_provider("openai", api_key_env="OPENAI_API_KEY", max_concurrent_runs=5)
            await store.upsert_provider("anthropic", api_key_env="ANTHROPIC_API_KEY", max_concurrent_runs=3)
            for ag in await store.list_agent_profiles(include_disabled=True):
                if ag.slug == "default-reviewer":
                    await store.update_agent_profile(ag.id, provider_name="openai", model="gpt-5")
            no_pref = await acts.resolve_stage_agent(
                gh_repo.id, "planned", "review", None, (), (), "anthropic", "claude-sonnet-4-6", False
            )
            with_pref = await acts.resolve_stage_agent(
                gh_repo.id, "planned", "review", None, (), (), "anthropic", "claude-sonnet-4-6", True
            )
            assert no_pref is not None and no_pref.provider_name == "openai"
            assert with_pref is not None and with_pref.provider_name == "anthropic"

            # Disabled allocated agent fails closed (does not silently fall back)
            for ag in await store.list_agent_profiles(include_disabled=True):
                if ag.slug == "default-builder":
                    await store.update_agent_profile(ag.id, enabled=False)
            with pytest.raises(ValueError, match="disabled"):
                await acts.resolve_stage_agent(gh_repo.id, "planned", "build", None, (), (), "openai", "gpt-5")

            # Dynamic execute_wave_merge rejects bare_git
            bare_repo = await store.register_repo(
                slug="acme/bare",
                forge="bare_git",
                default_branch="main",
                clone_url="https://github.com/acme/bare.git",
                enabled=True,
            )
            with pytest.raises(ValueError, match="Unsupported forge"):
                await acts.execute_wave_merge(bare_repo.id, bare_repo.slug, "eidos/wave", [], False, None)

            # Fallback respects disabled DB provider even when startup snapshot had it enabled
            for rule in await store.list_allocation_rules(stage="build", include_disabled=True):
                await store.delete_allocation_rule(rule.id)
            await store.upsert_provider("openai", api_key_env="OPENAI_API_KEY", max_concurrent_runs=5, enabled=False)
            with pytest.raises(ValueError, match="disabled"):
                await acts.resolve_stage_agent(gh_repo.id, "planned", "build", None, (), (), "openai", "gpt-5")

            # MCP referencing active provider's api_key_env (or GEMINI_API_KEY<->GOOGLE_API_KEY alias) is rejected at runtime
            from factory_core.contracts.workflows import ResolvedAgentSpec, ResolvedMcpSpec

            bad_spec = ResolvedAgentSpec(
                stage="review",
                agent_profile_id=None,
                agent_slug="bad",
                agent_version=None,
                role="reviewer",
                harness_name="goose",
                provider_name="openai",
                provider_api_key_env="OPENAI_API_KEY",
                provider_max_concurrent_runs=1,
                model="gpt-5",
                max_concurrent_runs=1,
                prompt_body="",
                mcps=(
                    ResolvedMcpSpec(
                        slug="leak",
                        transport="streamable_http",
                        url="https://ext.example.com/mcp",
                        auth_header_name="Authorization",
                        auth_token_env="OPENAI_API_KEY",
                    ),
                ),
            )
            with pytest.raises(ValueError, match="cannot reference provider API key env"):
                dyn_exec._build_mcp_specs_and_snapshot(bad_spec)
            alias_spec = ResolvedAgentSpec(
                stage="review",
                agent_profile_id=None,
                agent_slug="bad-alias",
                agent_version=None,
                role="reviewer",
                harness_name="goose",
                provider_name="google",
                provider_api_key_env="GEMINI_API_KEY",
                provider_max_concurrent_runs=1,
                model="gemini-2.5-pro",
                max_concurrent_runs=1,
                prompt_body="",
                mcps=(
                    ResolvedMcpSpec(
                        slug="leak-alias",
                        transport="streamable_http",
                        url="https://ext.example.com/mcp",
                        auth_header_name="Authorization",
                        auth_token_env="GOOGLE_API_KEY",
                    ),
                ),
            )
            with pytest.raises(ValueError, match="cannot reference provider API key env"):
                dyn_exec._build_mcp_specs_and_snapshot(alias_spec)

            # LocalDockerSandboxRunner.run_stage sets cancel_event and waits for worker thread on CancelledError
            import threading

            from factory_core.runner.docker_runner import DockerRunConfig
            from worker.services.sandboxes import LocalDockerSandboxRunner

            started_ev = threading.Event()
            saw_cancel_ev = threading.Event()

            from worker.services import sandboxes as sb_mod

            orig_ldr = sb_mod.LocalDockerRunner

            class _SlowCancelRunner:
                def __init__(self, adapter: Any, *, config: Any) -> None:
                    self._config = config

                def run(self, request: Any, *, cancel_event: Any = None) -> Any:
                    started_ev.set()
                    if cancel_event is not None:
                        cancel_event.wait(timeout=5.0)
                        if cancel_event.is_set():
                            saw_cancel_ev.set()
                    return type(
                        "_R",
                        (),
                        {
                            "exit_code": 130,
                            "timed_out": False,
                            "patch_path": str(tmp_path / "none.diff"),
                            "stdout_path": str(tmp_path / "none.out"),
                            "stderr_path": str(tmp_path / "none.err"),
                        },
                    )()

            sb_mod.LocalDockerRunner = cast(Any, _SlowCancelRunner)
            try:
                lds = LocalDockerSandboxRunner(docker_config=DockerRunConfig(image="img:0.1"))
                rt = asyncio.create_task(
                    lds.run_stage(
                        role="builder",
                        prompt="p",
                        repo_path=tmp_path,
                        base_ref="HEAD",
                        provider="openai",
                        model="gpt-5",
                        api_key_env="OPENAI_API_KEY",
                        read_only=True,
                        timeout_seconds=10,
                        max_turns=2,
                    )
                )
                for _ in range(500):
                    if started_ev.is_set() or rt.done():
                        break
                    await asyncio.sleep(0.01)
                assert started_ev.is_set()
                rt.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await rt
                assert saw_cancel_ev.is_set()
            finally:
                sb_mod.LocalDockerRunner = orig_ldr

            # Transient heartbeat DB errors cancel stage before TTL expires
            flaky_exec = FactoryStageExecutor(
                config=cfg,
                repo_path=tmp_path,
                broker=cast(Any, object()),
                sandbox_runner=_StubSandbox(delay_seconds=10.0),
                artifact_store=FilesystemPatchArtifactStore(tmp_path / "flaky-art"),
                state_store=store,
                worker_id="w-flaky",
                lease_ttl_seconds=3,
            )
            orig_hb = store.heartbeat_runtime_lease

            async def _err_hb(lease_id: str, *, worker_id: str, ttl_seconds: int = 120) -> bool:
                raise RuntimeError("pg blip")

            store.heartbeat_runtime_lease = _err_hb  # type: ignore[method-assign]
            try:
                await store.upsert_ticket(1, repo_id=gh_repo.id, title="T-flaky", body="desc", mode="planned")
                with pytest.raises(RuntimeError, match="Runtime lease lost"):
                    await flaky_exec.triage_ticket(
                        gh_repo.id,
                        1,
                        "T-flaky",
                        "desc",
                        ResolvedAgentSpec(
                            stage="triage",
                            agent_profile_id=None,
                            agent_slug="t",
                            agent_version=None,
                            role="triage",
                            harness_name="goose",
                            provider_name="anthropic",
                            provider_api_key_env="ANTHROPIC_API_KEY",
                            provider_max_concurrent_runs=2,
                            model="claude-sonnet-4-6",
                            max_concurrent_runs=2,
                            prompt_body="",
                        ),
                    )
            finally:
                store.heartbeat_runtime_lease = orig_hb  # type: ignore[method-assign]
        finally:
            exec_mod.clone_remote_repo_isolated = orig_clone_exec
            sandboxes_mod.clone_remote_repo_isolated = orig_clone_sb

    asyncio.run(_run_dynamic())
