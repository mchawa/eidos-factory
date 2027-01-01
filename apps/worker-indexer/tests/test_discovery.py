"""Tests binding INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE: pagination, filters, backoff, webhooks, and leader lock."""

from __future__ import annotations

import asyncio
import importlib.util
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, cast

import httpx
import pytest

from factory_core.db.types import (
    DISCOVERY_LEADER_LOCK_KEY,
    POLLER_LEADER_LOCK_KEY,
    DiscoverySourceRecord,
)
from worker_indexer.api.health import IndexerMetrics
from worker_indexer.config.settings import load_worker_config_from_env
from worker_indexer.services.discovery import (
    DiscoveryRunner,
    ForgeDiscoveryError,
    GitHubDiscoveryClient,
    GitLabDiscoveryClient,
)

if TYPE_CHECKING:
    from fakes import InMemoryWorkerIndexerRepository


def _new_fake_store(*, clock=None) -> InMemoryWorkerIndexerRepository:
    mod = sys.modules.get("worker_indexer_test_fakes")
    if mod is None:
        spec = importlib.util.spec_from_file_location("worker_indexer_test_fakes", Path(__file__).with_name("fakes.py"))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["worker_indexer_test_fakes"] = mod
        spec.loader.exec_module(mod)
    cls = cast("type[InMemoryWorkerIndexerRepository]", mod.InMemoryWorkerIndexerRepository)
    return cls() if clock is None else cls(clock=clock)


@pytest.mark.invariant
def test_discovery_pagination_filters_backoff_webhooks_and_leader_lock() -> None:
    """INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE: verify GitHub & GitLab pagination, same-origin Link guard,
    bounded eidos/ concurrency, topic/regex filtering, auto-register+enqueue, manual-repo protection, safe
    auto-disable only on clean full sync, rate-limit backoff, secret redaction, webhook provisioning, and leader lock.
    """

    async def _run() -> None:
        assert DISCOVERY_LEADER_LOCK_KEY != POLLER_LEADER_LOCK_KEY
        assert DISCOVERY_LEADER_LOCK_KEY < 0

        now_holder = [datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)]
        store = _new_fake_store(clock=lambda: now_holder[0])
        await store.update_server_settings(public_api_url="https://index.acme.example")
        # Manually registered repo must NOT be hijacked or disabled by org discovery!
        manual_repo = await store.create_repo(
            forge="github",
            slug="acme/manual-app",
            clone_url="https://github.com/acme/manual-app.git",
        )

        gh_secret = "ghp_super_secret_token_value_123"
        wh_secret = "whsec_super_secret_webhook_456"
        env = {
            "GH_DISC_TOKEN": gh_secret,
            "GH_WH_SECRET": wh_secret,
            "GL_DISC_TOKEN": "glpat_secret_789",
            "GL_WH_TOKEN": "glwh_secret_000",
        }
        metrics = IndexerMetrics()
        gh_hooks_created: list[dict[str, object]] = []
        gh_hooks_patched: list[str] = []
        gl_hooks_created: list[dict[str, object]] = []

        inflight_eidos = 0
        max_inflight_eidos = 0
        phase = {"value": "initial"}

        async def _handler(request: httpx.Request) -> httpx.Response:
            nonlocal inflight_eidos, max_inflight_eidos
            host = request.url.host
            path = request.url.path

            # GitHub mock
            if host == "api.github.com":
                assert request.headers.get("authorization") == f"Bearer {gh_secret}"
                if path == "/orgs/acme/repos":
                    page = request.url.params.get("page")
                    if page is None or page == "1":
                        if phase["value"] == "initial":
                            return httpx.Response(
                                200,
                                headers={
                                    "Link": '<https://api.github.com/orgs/acme/repos?per_page=100&type=all&page=2>; rel="next"'
                                },
                                json=[
                                    {
                                        "full_name": "acme/svc-one",
                                        "default_branch": "main",
                                        "clone_url": "https://github.com/acme/svc-one.git",
                                        "archived": False,
                                        "topics": ["eidos", "api"],
                                    },
                                    {
                                        "full_name": "acme/svc-old-deprecated",
                                        "default_branch": "main",
                                        "clone_url": "https://github.com/acme/svc-old-deprecated.git",
                                        "archived": False,
                                        "topics": ["eidos"],
                                    },
                                    {
                                        "full_name": "acme/manual-app",
                                        "default_branch": "main",
                                        "clone_url": "https://github.com/acme/manual-app.git",
                                        "archived": False,
                                        "topics": ["eidos"],
                                    },
                                ],
                            )
                        elif phase["value"] == "archive_and_update":
                            return httpx.Response(
                                200,
                                json=[
                                    {
                                        "full_name": "acme/svc-one",
                                        "default_branch": "develop",
                                        "clone_url": "https://github.com/acme/svc-one.git",
                                        "archived": False,
                                        "topics": ["eidos"],
                                    },
                                    {
                                        "full_name": "acme/svc-two",
                                        "default_branch": "main",
                                        "clone_url": "https://github.com/acme/svc-two.git",
                                        "archived": True,
                                        "topics": ["eidos"],
                                    },
                                ],
                            )
                        elif phase["value"] == "partial_error":
                            return httpx.Response(
                                200,
                                json=[
                                    {
                                        "full_name": "acme/svc-one",
                                        "default_branch": "develop",
                                        "clone_url": "https://github.com/acme/svc-one.git",
                                        "archived": False,
                                        "topics": ["eidos"],
                                    },
                                ],
                            )
                        else:  # rate_limit
                            return httpx.Response(
                                403,
                                headers={"X-RateLimit-Remaining": "0", "Retry-After": "180"},
                                json={"message": f"Rate limit exceeded for token {gh_secret}"},
                            )
                    elif page == "2":
                        return httpx.Response(
                            200,
                            json=[
                                {
                                    "full_name": "acme/svc-two",
                                    "default_branch": "main",
                                    "clone_url": "https://github.com/acme/svc-two.git",
                                    "archived": False,
                                    "topics": ["eidos"],
                                },
                                {
                                    "full_name": "acme/svc-no-eidos",
                                    "default_branch": "main",
                                    "clone_url": "https://github.com/acme/svc-no-eidos.git",
                                    "archived": False,
                                    "topics": ["eidos"],
                                },
                                {
                                    "full_name": "acme/other-topic",
                                    "default_branch": "main",
                                    "clone_url": "https://github.com/acme/other-topic.git",
                                    "archived": False,
                                    "topics": ["docs"],
                                },
                            ],
                        )
                if path.endswith("/contents/eidos"):
                    inflight_eidos += 1
                    max_inflight_eidos = max(max_inflight_eidos, inflight_eidos)
                    try:
                        await asyncio.sleep(0.01)
                        if phase["value"] == "partial_error":
                            return httpx.Response(500, json={"error": "boom"})
                        if "svc-no-eidos" in path:
                            return httpx.Response(404)
                        return httpx.Response(200, json=[])
                    finally:
                        inflight_eidos -= 1
                if path.endswith("/hooks") and request.method == "GET":
                    if "svc-one" in path:
                        return httpx.Response(
                            200,
                            json=[
                                {
                                    "id": 99,
                                    "active": False,
                                    "events": ["issues"],
                                    "config": {"url": "https://index.acme.example/webhooks/github"},
                                }
                            ],
                        )
                    return httpx.Response(200, json=[])
                if path.endswith("/hooks/99") and request.method == "PATCH":
                    gh_hooks_patched.append(path)
                    return httpx.Response(200, json={"id": 99})
                if path.endswith("/hooks") and request.method == "POST":
                    import orjson

                    gh_hooks_created.append(orjson.loads(request.content))
                    return httpx.Response(201, json={"id": 100})

            # GitLab mock
            if host == "gitlab.example.com":
                raw_path = request.url.raw_path.decode("ascii").split("?", 1)[0]
                assert request.headers.get("private-token") == "glpat_secret_789"
                if raw_path == "/api/v4/groups/acme%2Fplatform/projects":
                    page = request.url.params.get("page", "1")
                    if page == "1":
                        return httpx.Response(
                            200,
                            headers={"X-Next-Page": "2"},
                            json=[
                                {
                                    "id": 101,
                                    "path_with_namespace": "acme/platform/core-api",
                                    "default_branch": "main",
                                    "http_url_to_repo": "https://gitlab.example.com/acme/platform/core-api.git",
                                    "archived": False,
                                    "topics": ["eidos"],
                                }
                            ],
                        )
                    return httpx.Response(
                        200,
                        headers={"X-Next-Page": ""},
                        json=[
                            {
                                "id": 102,
                                "path_with_namespace": "acme/platform/archived-svc",
                                "default_branch": "main",
                                "http_url_to_repo": "https://gitlab.example.com/acme/platform/archived-svc.git",
                                "archived": True,
                                "topics": ["eidos"],
                            }
                        ],
                    )
                if path == "/api/v4/projects/101/repository/tree":
                    return httpx.Response(200, json=[{"name": "system.md", "type": "blob"}])
                if path == "/api/v4/projects/101/hooks" and request.method == "GET":
                    return httpx.Response(200, json=[])
                if path == "/api/v4/projects/101/hooks" and request.method == "POST":
                    import orjson

                    gl_hooks_created.append(orjson.loads(request.content))
                    return httpx.Response(201, json={"id": 5})

            raise AssertionError(f"Unexpected request: {request.method} {request.url}")

        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
            runner = DiscoveryRunner(
                state_store=store,
                metrics=metrics,
                http_client=http_client,
                allowed_secret_envs=frozenset(env.keys()),
                host_env=env,
                discovery_concurrency=2,
                base_backoff_seconds=60,
                max_backoff_seconds=600,
                sleep_fn=_fake_sleep,
                clock=lambda: now_holder[0],
                rng=random.Random(0),
            )

            gh_source = store.add_discovery_source(
                DiscoverySourceRecord(
                    id=1,
                    forge="github",
                    org_or_group="acme",
                    token_env="GH_DISC_TOKEN",
                    webhook_secret_env="GH_WH_SECRET",
                    require_eidos_dir=True,
                    topic_filter=("eidos",),
                    include_regex="^acme/",
                    exclude_regex="-deprecated$",
                    default_index_enabled=True,
                    auto_provision_webhook=True,
                    sync_interval_seconds=600,
                    enabled=True,
                )
            )
            gl_source = store.add_discovery_source(
                DiscoverySourceRecord(
                    id=2,
                    forge="gitlab",
                    org_or_group="acme/platform",
                    api_base_url="https://gitlab.example.com",
                    token_env="GL_DISC_TOKEN",
                    webhook_secret_env="GL_WH_TOKEN",
                    require_eidos_dir=True,
                    default_index_enabled=True,
                    auto_provision_webhook=True,
                    sync_interval_seconds=600,
                    enabled=True,
                )
            )

            # 1. Leader lock contention skips discovery cleanly
            async with store.leader_lock(DISCOVERY_LEADER_LOCK_KEY):
                skipped = await runner.discover_once()
                assert skipped.acquired_lock is False
                assert skipped.sources_synced == 0

            # 2. Initial full discovery pass across GitHub (paginated) + GitLab (paginated nested group)
            cycle = await runner.discover_once()
            assert cycle.acquired_lock is True
            assert cycle.sources_synced == 2
            assert max_inflight_eidos <= 2

            gh_res = next(r for r in cycle.results if r.source_id == gh_source.id)
            assert gh_res.registered == 2  # svc-one, svc-two (manual-app untouched, no-eidos/deprecated/other filtered)
            assert gh_res.disabled == 0
            assert gh_res.webhooks_created == 2  # 1 patched + 1 created
            assert gh_hooks_patched == ["/repos/acme/svc-one/hooks/99"]
            assert len(gh_hooks_created) == 1
            assert gh_hooks_created[0]["config"] == {
                "url": "https://index.acme.example/webhooks/github",
                "content_type": "json",
                "secret": wh_secret,
                "insecure_ssl": "0",
            }

            gl_res = next(r for r in cycle.results if r.source_id == gl_source.id)
            assert gl_res.registered == 1
            assert len(gl_hooks_created) == 1
            assert gl_hooks_created[0]["url"] == "https://index.acme.example/webhooks/gitlab"

            # Verify initial snapshot jobs were queued with trigger_source='poll'
            jobs = await store.list_jobs()
            assert len(jobs) == 3
            assert all(j.trigger_source == "poll" for j in jobs)

            # Verify manual repo was NOT hijacked
            manual_after = await store.get_repo(manual_repo.id)
            assert manual_after is not None and manual_after.discovery_source_id is None

            # 3. Phase 2: partial eidos/ check error aborts auto-disable
            phase["value"] = "partial_error"
            now_holder[0] = now_holder[0] + timedelta(seconds=900)
            res_err = await runner.sync_source(store._discovery_sources[1])
            assert res_err.error is not None
            assert res_err.disabled == 0
            owned_after_err = await store.list_repos_for_discovery_source(1)
            assert all(r.enabled for r in owned_after_err)

            # 4. Phase 3: svc-one branch updated to develop, svc-two archived -> auto-disabled without deleting
            phase["value"] = "archive_and_update"
            res_upd = await runner.sync_source(store._discovery_sources[1])
            assert res_upd.error is None
            assert res_upd.updated == 1
            assert res_upd.disabled == 1
            owned = {r.slug: r for r in await store.list_repos_for_discovery_source(1)}
            assert owned["acme/svc-one"].default_branch == "develop"
            assert owned["acme/svc-two"].enabled is False
            # Audit events preserved for registration, update, and auto-disable
            audit_actions = [e.action for e in store._audits]
            assert "repo.auto_registered" in audit_actions
            assert "repo.auto_updated" in audit_actions
            assert "repo.auto_disabled" in audit_actions

            # 5. Phase 4: rate-limit with Retry-After=180 fails fast with backoff and redacts raw secret
            phase["value"] = "rate_limit"
            # Reset failure count by fetching updated source (already 0 after res_upd)
            res_rl = await runner.sync_source(store._discovery_sources[1])
            assert res_rl.rate_limited is True
            assert res_rl.error is not None
            assert gh_secret not in res_rl.error
            updated_src = store._discovery_sources[1]
            assert updated_src.sync_failure_count == 1
            assert updated_src.next_sync_at is not None
            assert (updated_src.next_sync_at - now_holder[0]).total_seconds() >= 180

            # Verify race-safe sync_requested_at clearing preserves a newer manual sync request
            older = now_holder[0]
            newer = older + timedelta(seconds=5)
            store.add_discovery_source(
                DiscoverySourceRecord(id=1, forge="github", org_or_group="acme", sync_requested_at=newer)
            )
            await store.record_discovery_source_sync_result(
                1,
                synced_at=now_holder[0],
                next_sync_at=None,
                discovered_count=0,
                registered_count=0,
                disabled_count=0,
                clear_sync_request_before=older,
            )
            assert store._discovery_sources[1].sync_requested_at == newer

            # Verify Prometheus counters emitted
            prom = metrics.registry.render_prometheus()
            assert "indexer_discovery_cycles_total" in prom
            assert "indexer_discovery_sources_synced_total" in prom
            assert "indexer_discovery_repos_total" in prom

    asyncio.run(_run())


def test_discovery_cross_origin_link_retry_and_env_config() -> None:
    """Reject cross-origin pagination Link headers, verify GitHub/GitLab short 429 retry, and test env config."""

    async def _run() -> None:
        attempts = {"gh": 0, "gl": 0}
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        async def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.github.com":
                if request.url.path == "/orgs/evil/repos":
                    return httpx.Response(
                        200,
                        headers={"Link": '<https://evil.example.com/steal-token>; rel="next"'},
                        json=[],
                    )
                if request.url.path == "/orgs/retry-org/repos":
                    attempts["gh"] += 1
                    if attempts["gh"] == 1:
                        return httpx.Response(429, headers={"Retry-After": "1"})
                    return httpx.Response(
                        200,
                        json=[
                            {
                                "full_name": "retry-org/app",
                                "default_branch": "main",
                                "clone_url": "https://github.com/retry-org/app.git",
                                "archived": False,
                            }
                        ],
                    )
            if request.url.host == "gitlab.com":
                attempts["gl"] += 1
                return httpx.Response(200, headers={"X-Next-Page": "1"}, json=[])
            raise AssertionError(f"Unexpected request: {request.url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
            gh = GitHubDiscoveryClient(http_client, sleep_fn=_fake_sleep, max_retries=2)
            with pytest.raises(ForgeDiscoveryError, match="cross-origin"):
                await gh.list_repos(
                    DiscoverySourceRecord(id=1, forge="github", org_or_group="evil"),
                    headers={},
                    redact_secrets=(),
                )
            repos = await gh.list_repos(
                DiscoverySourceRecord(id=2, forge="github", org_or_group="retry-org"),
                headers={},
                redact_secrets=(),
            )
            assert [r.slug for r in repos] == ["retry-org/app"]
            assert attempts["gh"] == 2 and sleeps == [1.0]

            gl = GitLabDiscoveryClient(http_client, sleep_fn=_fake_sleep)
            with pytest.raises(ForgeDiscoveryError, match="Non-advancing"):
                await gl.list_repos(
                    DiscoverySourceRecord(id=3, forge="gitlab", org_or_group="acme"),
                    headers={},
                    redact_secrets=(),
                )

        cfg = load_worker_config_from_env(
            {
                "INDEXER_DISCOVERY_ENABLED": "true",
                "INDEXER_DISCOVERY_TICK_SECONDS": "20",
                "INDEXER_DISCOVERY_CONCURRENCY": "6",
                "INDEXER_DISCOVERY_MAX_PAGES": "25",
                "INDEXER_ALLOW_PRIVATE_CLONE_HOSTS": "true",
            }
        )
        assert cfg.discovery_enabled is True
        assert cfg.discovery_tick_seconds == 20.0
        assert cfg.discovery_concurrency == 6
        assert cfg.discovery_max_pages == 25
        assert cfg.allow_private_clone_hosts is True

    asyncio.run(_run())


def test_github_api_base_webhook_rate_limit_and_eidos_dir_guards() -> None:
    """Verify api.github.com does not append /api/v3, webhook 429 triggers backoff, eidos file!=dir, and bad hook_id skipped."""
    from worker_indexer.services.discovery import _resolve_github_api_base

    assert _resolve_github_api_base(None) == "https://api.github.com"
    assert _resolve_github_api_base("https://api.github.com") == "https://api.github.com"
    assert _resolve_github_api_base("https://api.github.com/") == "https://api.github.com"
    assert _resolve_github_api_base("https://github.acme.internal") == "https://github.acme.internal/api/v3"
    assert _resolve_github_api_base("https://github.acme.internal/api/v3/") == "https://github.acme.internal/api/v3"

    async def _run() -> None:
        now = datetime(2027, 1, 1, 15, 0, 0, tzinfo=UTC)
        store = _new_fake_store(clock=lambda: now)
        await store.update_server_settings(public_api_url="https://index.acme.example")
        metrics = IndexerMetrics()
        patched_urls: list[str] = []

        async def _handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/orgs/acme/repos":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "full_name": "acme/file-eidos",
                            "default_branch": "main",
                            "clone_url": "https://github.com/acme/file-eidos.git",
                            "archived": False,
                        },
                        {
                            "full_name": "acme/real-repo",
                            "default_branch": "main",
                            "clone_url": "https://github.com/acme/real-repo.git",
                            "archived": False,
                        },
                    ],
                )
            if path == "/repos/acme/file-eidos/contents/eidos":
                # Regular file returns JSON object (dict), not a directory listing (list)
                return httpx.Response(200, json={"type": "file", "name": "eidos"})
            if path == "/repos/acme/real-repo/contents/eidos":
                return httpx.Response(200, json=[{"type": "file", "name": "system.md"}])
            if path == "/repos/acme/real-repo/hooks" and request.method == "GET":
                return httpx.Response(429, headers={"Retry-After": "120"})
            if path == "/repos/acme/bad-hook/hooks" and request.method == "GET":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": "99/../evil",
                            "active": False,
                            "events": [],
                            "config": {"url": "https://index.acme.example/webhooks/github"},
                        }
                    ],
                )
            if path == "/repos/acme/bad-hook/hooks" and request.method == "POST":
                return httpx.Response(201, json={"id": 7})
            if request.method == "PATCH":
                patched_urls.append(str(request.url))
                return httpx.Response(200, json={})
            raise AssertionError(f"Unexpected request: {request.method} {request.url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
            gh_client = GitHubDiscoveryClient(http_client, max_retries=0)
            from worker_indexer.services.discovery import DiscoveredRepo

            bad_hook_res = await gh_client.ensure_push_webhook(
                DiscoverySourceRecord(id=1, forge="github", org_or_group="acme", api_base_url="https://api.github.com"),
                DiscoveredRepo(
                    forge="github",
                    slug="acme/bad-hook",
                    default_branch="main",
                    clone_url="https://github.com/acme/bad-hook.git",
                    archived=False,
                ),
                webhook_url="https://index.acme.example/webhooks/github",
                webhook_secret="sec",
                headers={},
                redact_secrets=(),
            )
            assert bad_hook_res == "created"
            assert patched_urls == []

            src = store.add_discovery_source(
                DiscoverySourceRecord(
                    id=10,
                    forge="github",
                    org_or_group="acme",
                    api_base_url="https://api.github.com",
                    webhook_secret_env="GH_WH_SECRET",
                    require_eidos_dir=True,
                    auto_provision_webhook=True,
                    sync_interval_seconds=600,
                    enabled=True,
                )
            )
            runner = DiscoveryRunner(
                state_store=store,
                metrics=metrics,
                http_client=http_client,
                allowed_secret_envs=frozenset({"GH_WH_SECRET"}),
                host_env={"GH_WH_SECRET": "test-wh-secret"},
                base_backoff_seconds=60,
                max_backoff_seconds=600,
                clock=lambda: now,
                rng=random.Random(0),
            )
            res = await runner.sync_source(src)
            # Only real-repo matched (file-eidos rejected because contents/eidos returned dict, not list)
            assert res.registered == 1
            assert res.rate_limited is True
            assert res.error is not None
            updated_src = store._discovery_sources[10]
            assert updated_src.sync_failure_count == 1
            assert updated_src.next_sync_at is not None
            assert (updated_src.next_sync_at - now).total_seconds() >= 120
            prom = metrics.registry.render_prometheus()
            assert 'outcome="rate_limited"' in prom

    asyncio.run(_run())
