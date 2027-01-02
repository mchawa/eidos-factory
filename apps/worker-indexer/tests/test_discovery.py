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

            # 4. Phase 3: svc-one branch renamed main -> develop (H9 migrates tracked_branches & enqueues rebuild!),
            # svc-two archived -> auto-disabled without deleting
            phase["value"] = "archive_and_update"
            res_upd = await runner.sync_source(store._discovery_sources[1])
            assert res_upd.error is None
            assert res_upd.updated == 1
            assert res_upd.disabled == 1
            owned = {r.slug: r for r in await store.list_repos_for_discovery_source(1)}
            assert owned["acme/svc-one"].default_branch == "develop"
            assert owned["acme/svc-one"].tracked_branches == ("develop",)
            assert owned["acme/svc-two"].enabled is False
            svc_one_jobs = await store.list_jobs(repo_id=owned["acme/svc-one"].id)
            assert any(j.branch == "develop" for j in svc_one_jobs)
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
    assert _resolve_github_api_base("https://github.com.") == "https://api.github.com"
    assert _resolve_github_api_base("https://api.tenant.ghe.com.") == "https://api.tenant.ghe.com"
    assert _resolve_github_api_base("https://tenant.ghe.com") == "https://api.tenant.ghe.com"
    assert _resolve_github_api_base("https://tenant.ghe.com.") == "https://api.tenant.ghe.com"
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


def test_discovery_hardening_slugs_inactive_webhooks_retry_after_and_isolation(tmp_path: Path) -> None:
    """Verify .github/_internal slugs, skipped_invalid non-blocking auto-disable, disabled/empty/pending-delete repos,
    webhook verification/non-JSON/POST max_retries=0/dedup/index_enabled skip/webhook_error metric, RFC 8288 Link,
    Retry-After inf/HTTP-date, github.com/api.*.ghe.com resolution, CancelledError re-raise, finished_at timestamp,
    per-source fault isolation, and MirrorCache private/loopback forwarding.
    """
    from factory_core.storage import FilesystemSnapshotStore
    from worker_indexer.services.discovery import (
        DiscoveredRepo,
        _extract_next_github_link,
        _parse_retry_after_seconds,
        _resolve_github_api_base,
    )
    from worker_indexer.services.worker import build_worker_runtime

    # 1. _resolve_github_api_base: github.com and api.*.ghe.com
    assert _resolve_github_api_base("https://github.com") == "https://api.github.com"
    assert _resolve_github_api_base("https://github.com/") == "https://api.github.com"
    assert _resolve_github_api_base("https://api.acme.ghe.com") == "https://api.acme.ghe.com"
    assert _resolve_github_api_base("https://api.acme.ghe.com/") == "https://api.acme.ghe.com"

    # 2. _LINK_NEXT_RE: RFC 8288 unquoted rel=next and intervening link params
    assert (
        _extract_next_github_link(
            "<https://api.github.com/orgs/acme/repos?page=1>; rel=prev, "
            '<https://api.github.com/orgs/acme/repos?page=2>; type="application/json"; rel=next; title="p2"'
        )
        == "https://api.github.com/orgs/acme/repos?page=2"
    )
    assert _extract_next_github_link('<https://api.github.com/p2>; rel="prev next"') == "https://api.github.com/p2"
    assert _extract_next_github_link('<https://api.github.com/p2>; rel="nextpage"') is None

    # 3. _parse_retry_after_seconds: rejects inf/NaN and parses RFC 9110 HTTP-date
    now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)
    assert _parse_retry_after_seconds(httpx.Headers({"Retry-After": "inf"}), now=now) is None
    assert _parse_retry_after_seconds(httpx.Headers({"Retry-After": "nan"}), now=now) is None
    assert _parse_retry_after_seconds(httpx.Headers({"X-RateLimit-Reset": "inf"}), now=now) is None
    http_date_secs = _parse_retry_after_seconds(
        httpx.Headers({"Retry-After": "Fri, 01 Jan 2027 12:02:30 GMT"}),
        now=now,
    )
    assert http_date_secs == pytest.approx(150.0, abs=1.0)

    # 4. build_worker_runtime forwards allow_private_clone_hosts & allow_loopback_clone_hosts to MirrorCache
    cfg = load_worker_config_from_env(
        {
            "INDEXER_WORK_DIR": str(tmp_path / "work"),
            "INDEXER_ALLOW_PRIVATE_CLONE_HOSTS": "true",
            "INDEXER_ALLOW_LOOPBACK_CLONE_HOSTS": "true",
        }
    )
    rt_store = _new_fake_store()
    worker, _app = build_worker_runtime(
        state_store=rt_store,
        snapshot_store=FilesystemSnapshotStore(tmp_path / "snaps"),
        config=cfg,
    )
    assert worker.builder.mirror_cache.allow_private_host is True
    assert worker.builder.mirror_cache.allow_loopback is True

    async def _run() -> None:
        clock = [datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)]
        store = _new_fake_store(clock=lambda: clock[0])
        await store.update_server_settings(public_api_url="https://index.acme.example")
        metrics = IndexerMetrics()

        eidos_calls: list[str] = []
        hook_post_calls = 0
        hook_patch_calls: list[str] = []
        gl_put_calls: list[str] = []
        gl_post_calls = 0

        async def _handler(request: httpx.Request) -> httpx.Response:
            nonlocal hook_post_calls, gl_post_calls
            host = request.url.host
            path = request.url.path
            if host == "api.github.com":
                if path == "/orgs/acme/repos":
                    # Simulate elapsed sync time so finished_at > initial start time
                    clock[0] = clock[0] + timedelta(seconds=45)
                    return httpx.Response(
                        200,
                        json=[
                            # Valid .github and _internal repos + duplicate entry
                            {
                                "full_name": "acme/.github",
                                "default_branch": "main",
                                "clone_url": "https://github.com/acme/.github.git",
                                "archived": False,
                            },
                            {
                                "full_name": "acme/.github",
                                "default_branch": "main",
                                "clone_url": "https://github.com/acme/.github.git",
                                "archived": False,
                            },
                            {
                                "full_name": "acme/_internal",
                                "default_branch": "main",
                                "clone_url": "https://github.com/acme/_internal.git",
                                "archived": False,
                            },
                            # Disabled repo (should auto-disable without calling has_eidos_dir)
                            {
                                "full_name": "acme/disabled-repo",
                                "default_branch": "main",
                                "clone_url": "https://github.com/acme/disabled-repo.git",
                                "archived": False,
                                "disabled": True,
                            },
                            # Empty repo (should skip before has_eidos_dir)
                            {
                                "full_name": "acme/empty-repo",
                                "default_branch": "main",
                                "clone_url": "https://github.com/acme/empty-repo.git",
                                "archived": False,
                                "empty_repo": True,
                            },
                            # Malformed entry (skipped_invalid=1 must NOT block auto-disable!)
                            {
                                "full_name": "acme/-bad-option",
                                "default_branch": "main",
                                "clone_url": "https://github.com/acme/bad.git",
                                "archived": False,
                            },
                        ],
                    )
                if path.endswith("/contents/eidos"):
                    eidos_calls.append(path)
                    return httpx.Response(200, json=[{"name": "system.md"}])
                if path == "/repos/acme/.github/hooks" and request.method == "GET":
                    # First entry has invalid id -> must CONTINUE to second entry (which has wrong content_type & events=None)
                    return httpx.Response(
                        200,
                        json=[
                            {
                                "id": "bad",
                                "active": False,
                                "events": None,
                                "config": {"url": "https://index.acme.example/webhooks/github"},
                            },
                            {
                                "id": 77,
                                "active": True,
                                "events": None,
                                "config": {
                                    "url": "https://index.acme.example/webhooks/github",
                                    "content_type": "form",
                                    "insecure_ssl": "1",
                                },
                            },
                        ],
                    )
                if path == "/repos/acme/.github/hooks/77" and request.method == "PATCH":
                    hook_patch_calls.append(path)
                    return httpx.Response(200, json={"id": 77})
                if path == "/repos/acme/_internal/hooks" and request.method == "GET":
                    return httpx.Response(200, json=[])
                if path == "/repos/acme/_internal/hooks" and request.method == "POST":
                    hook_post_calls += 1
                    # 500 on POST must NOT be retried (max_retries=0)
                    return httpx.Response(500, text="internal server error")
                if path == "/orgs/nonjson/repos":
                    return httpx.Response(200, content=b"<html>not json secret-tok</html>")
            if host == "gitlab.example.com":
                raw_path = request.url.raw_path.decode("ascii").split("?", 1)[0]
                if raw_path == "/api/v4/groups/gl-org/projects":
                    return httpx.Response(
                        200,
                        json=[
                            {
                                "id": 201,
                                "path_with_namespace": "gl-org/ok-svc",
                                "default_branch": "main",
                                "http_url_to_repo": "https://gitlab.example.com/gl-org/ok-svc.git",
                                "archived": False,
                                "empty_repo": False,
                                "repository_access_level": "enabled",
                            },
                            {
                                "id": 202,
                                "path_with_namespace": "gl-org/empty-svc",
                                "default_branch": "main",
                                "http_url_to_repo": "https://gitlab.example.com/gl-org/empty-svc.git",
                                "archived": False,
                                "empty_repo": True,
                            },
                            {
                                "id": 203,
                                "path_with_namespace": "gl-org/no-repo-svc",
                                "default_branch": "main",
                                "http_url_to_repo": "https://gitlab.example.com/gl-org/no-repo-svc.git",
                                "archived": False,
                                "repository_access_level": "disabled",
                            },
                            {
                                "id": 204,
                                "path_with_namespace": "gl-org/deleting-svc",
                                "default_branch": "main",
                                "http_url_to_repo": "https://gitlab.example.com/gl-org/deleting-svc.git",
                                "archived": False,
                                "marked_for_deletion_on": "2027-02-01",
                            },
                        ],
                    )
                if path == "/api/v4/projects/201/repository/tree":
                    eidos_calls.append(path)
                    return httpx.Response(200, json=[{"name": "system.md"}])
                if path == "/api/v4/projects/201/hooks" and request.method == "GET":
                    # enable_ssl_verification=False must trigger PUT update, not 'verified'
                    return httpx.Response(
                        200,
                        json=[
                            {"id": 0, "url": "https://index.acme.example/webhooks/gitlab", "push_events": False},
                            {
                                "id": 55,
                                "url": "https://index.acme.example/webhooks/gitlab",
                                "push_events": True,
                                "enable_ssl_verification": False,
                            },
                        ],
                    )
                if path == "/api/v4/projects/201/hooks/55" and request.method == "PUT":
                    gl_put_calls.append(path)
                    return httpx.Response(200, json={"id": 55})
                if path == "/api/v4/projects/201/hooks" and request.method == "POST":
                    gl_post_calls += 1
                    return httpx.Response(500)
            raise AssertionError(f"Unexpected request: {request.method} {request.url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
            # Non-JSON response is wrapped as redacted ForgeDiscoveryError
            gh_cli = GitHubDiscoveryClient(http_client, max_retries=2)
            with pytest.raises(ForgeDiscoveryError, match="invalid JSON") as exc_info:
                await gh_cli.list_repos(
                    DiscoverySourceRecord(id=99, forge="github", org_or_group="nonjson"),
                    headers={},
                    redact_secrets=("secret-tok",),
                )
            assert "secret-tok" not in str(exc_info.value)

            # Seed pre-existing owned repos that should be auto-disabled (even with skipped_invalid=1!)
            src_gh = store.add_discovery_source(
                DiscoverySourceRecord(
                    id=20,
                    forge="github",
                    org_or_group="acme",
                    webhook_secret_env="GH_WH",
                    require_eidos_dir=True,
                    auto_provision_webhook=True,
                    sync_interval_seconds=600,
                    enabled=True,
                )
            )
            await store.upsert_discovered_repo(
                source_id=20,
                forge="github",
                slug="acme/disabled-repo",
                default_branch="main",
                clone_url="https://github.com/acme/disabled-repo.git",
                token_env=None,
                webhook_secret_env=None,
                default_index_enabled=True,
            )

            src_gl = store.add_discovery_source(
                DiscoverySourceRecord(
                    id=21,
                    forge="gitlab",
                    org_or_group="gl-org",
                    api_base_url="https://gitlab.example.com",
                    webhook_secret_env="GL_WH",
                    require_eidos_dir=True,
                    auto_provision_webhook=True,
                    sync_interval_seconds=600,
                    enabled=True,
                )
            )
            await store.upsert_discovered_repo(
                source_id=21,
                forge="gitlab",
                slug="gl-org/deleting-svc",
                default_branch="main",
                clone_url="https://gitlab.example.com/gl-org/deleting-svc.git",
                token_env=None,
                webhook_secret_env=None,
                default_index_enabled=True,
            )

            runner = DiscoveryRunner(
                state_store=store,
                metrics=metrics,
                http_client=http_client,
                allowed_secret_envs=frozenset({"GH_WH", "GL_WH"}),
                host_env={"GH_WH": "gh-wh-sec", "GL_WH": "gl-wh-sec"},
                clock=lambda: clock[0],
                rng=random.Random(0),
                jitter_fraction=0.0,
            )

            gh_res = await runner.sync_source(src_gh)
            assert gh_res.skipped_invalid == 1
            assert gh_res.registered == 2  # .github and _internal (deduplicated!)
            assert gh_res.disabled == 1  # disabled-repo auto-disabled despite skipped_invalid == 1!
            assert eidos_calls.count("/repos/acme/.github/contents/eidos") == 1
            assert "/repos/acme/disabled-repo/contents/eidos" not in eidos_calls
            assert "/repos/acme/empty-repo/contents/eidos" not in eidos_calls
            assert hook_patch_calls == ["/repos/acme/.github/hooks/77"]
            assert hook_post_calls == 1  # POST /hooks NOT retried on 500!
            assert gh_res.error is not None
            # finished_at was captured after the +45s list_repos call
            assert store._discovery_sources[20].last_synced_at == datetime(2027, 1, 1, 12, 0, 45, tzinfo=UTC)
            prom = metrics.registry.render_prometheus()
            assert 'outcome="webhook_error"' in prom

            gl_res = await runner.sync_source(src_gl)
            assert gl_res.registered == 1
            assert gl_res.disabled == 1  # deleting-svc auto-disabled
            assert gl_put_calls == ["/api/v4/projects/201/hooks/55"]
            assert gl_post_calls == 0

            # Skip webhook provisioning when default_index_enabled=False (rec.index_enabled is False)
            src_noindex = store.add_discovery_source(
                DiscoverySourceRecord(
                    id=22,
                    forge="gitlab",
                    org_or_group="gl-org",
                    api_base_url="https://gitlab.example.com",
                    webhook_secret_env="GL_WH",
                    require_eidos_dir=True,
                    default_index_enabled=False,
                    auto_provision_webhook=True,
                    sync_interval_seconds=600,
                    enabled=True,
                )
            )
            # Use a fresh slug not owned by source 21
            gl_put_calls.clear()
            no_idx_client_calls: list[str] = []

            class _NoIndexForgeClient:
                async def list_repos(self, *_a, **_kw):
                    return [
                        DiscoveredRepo(
                            forge="gitlab",
                            slug="gl-org/noindex-svc",
                            default_branch="main",
                            clone_url="https://gitlab.example.com/gl-org/noindex-svc.git",
                            archived=False,
                        )
                    ]

                async def has_eidos_dir(self, *_a, **_kw):
                    return True

                async def ensure_push_webhook(self, *_a, **_kw):
                    no_idx_client_calls.append("hook")
                    return "created"

            runner_noindex = DiscoveryRunner(
                state_store=store,
                gitlab_client=_NoIndexForgeClient(),
                github_client=_NoIndexForgeClient(),
                allowed_secret_envs=frozenset({"GL_WH"}),
                host_env={"GL_WH": "gl-wh-sec"},
            )
            res_ni = await runner_noindex.sync_source(src_noindex)
            assert res_ni.registered == 1
            assert no_idx_client_calls == []

            # CancelledError inside _check_eidos and _ensure_hook must propagate (never swallowed)
            class _CancelEidosClient:
                async def list_repos(self, *_a, **_kw):
                    return [
                        DiscoveredRepo(
                            forge="github",
                            slug="acme/cancel-eidos",
                            default_branch="main",
                            clone_url="https://github.com/acme/cancel-eidos.git",
                            archived=False,
                        )
                    ]

                async def has_eidos_dir(self, *_a, **_kw):
                    raise asyncio.CancelledError

                async def ensure_push_webhook(self, *_a, **_kw):
                    return "verified"

            runner_cancel1 = DiscoveryRunner(
                state_store=store,
                github_client=_CancelEidosClient(),
                gitlab_client=_CancelEidosClient(),
            )
            with pytest.raises(asyncio.CancelledError):
                await runner_cancel1.sync_source(src_gh)

            class _CancelHookClient:
                async def list_repos(self, *_a, **_kw):
                    return [
                        DiscoveredRepo(
                            forge="github",
                            slug="acme/cancel-hook",
                            default_branch="main",
                            clone_url="https://github.com/acme/cancel-hook.git",
                            archived=False,
                        )
                    ]

                async def has_eidos_dir(self, *_a, **_kw):
                    return True

                async def ensure_push_webhook(self, *_a, **_kw):
                    raise asyncio.CancelledError

            runner_cancel2 = DiscoveryRunner(
                state_store=store,
                github_client=_CancelHookClient(),
                gitlab_client=_CancelHookClient(),
                allowed_secret_envs=frozenset({"GH_WH"}),
                host_env={"GH_WH": "gh-wh-sec"},
            )
            with pytest.raises(asyncio.CancelledError):
                await runner_cancel2.sync_source(src_gh)

            # Per-source fault isolation in discover_once: DB error on source 1 must not abort source 2
            iso_store = _new_fake_store(clock=lambda: clock[0])
            iso_store.add_discovery_source(
                DiscoverySourceRecord(id=30, forge="github", org_or_group="broken-db", require_eidos_dir=False)
            )
            iso_store.add_discovery_source(
                DiscoverySourceRecord(id=31, forge="github", org_or_group="healthy-org", require_eidos_dir=False)
            )
            orig_record = iso_store.record_discovery_source_sync_result

            async def _flaky_record(source_id: int, **kwargs):
                if source_id == 30:
                    raise RuntimeError("simulated FK violation on deleted source 30")
                return await orig_record(source_id, **kwargs)

            iso_store.record_discovery_source_sync_result = _flaky_record  # type: ignore[method-assign]

            class _SimpleClient:
                async def list_repos(self, source: DiscoverySourceRecord, **_kw):
                    return [
                        DiscoveredRepo(
                            forge="github",
                            slug=f"{source.org_or_group}/app",
                            default_branch="main",
                            clone_url=f"https://github.com/{source.org_or_group}/app.git",
                            archived=False,
                        )
                    ]

                async def has_eidos_dir(self, *_a, **_kw):
                    return True

                async def ensure_push_webhook(self, *_a, **_kw):
                    return "verified"

            runner_iso = DiscoveryRunner(
                state_store=iso_store,
                github_client=_SimpleClient(),
                gitlab_client=_SimpleClient(),
            )
            cycle = await runner_iso.discover_once()
            assert cycle.acquired_lock is True
            assert cycle.sources_synced == 2
            by_id = {r.source_id: r for r in cycle.results}
            assert by_id[30].error is not None and "FK violation" in by_id[30].error
            assert by_id[31].error is None and by_id[31].registered == 1

    asyncio.run(_run())


@pytest.mark.invariant
def test_discovery_github_app_credential_profile_and_webhook_token(tmp_path: Path) -> None:
    """INV-DISCOVERY-GITHUB-APP-AND-CRED-PROFILES: verify reusable github_app profile org discovery,
    api_base_url inheritance, cached 401 refresh retry, credential_profile_id propagation with token_env=None,
    strict fail-closed webhook_token_env vs App token fallback, missing/mismatched profile fail-closed,
    and full JWT/token/PEM/webhook redaction.
    """
    import subprocess

    from factory_core.db.types import ForgeCredentialRecord
    from worker_indexer.services.github_app import GitHubAppTokenManager

    key_path = tmp_path / "app-pkcs8.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key_path)],
        check=True,
        capture_output=True,
    )
    pem_text = key_path.read_text(encoding="utf-8")

    async def _run() -> None:
        now = datetime(2027, 1, 2, 0, 0, 0, tzinfo=UTC)
        store = _new_fake_store(clock=lambda: now)
        await store.update_server_settings(public_api_url="https://index.acme.example")

        gh_profile = store.add_forge_credential(
            ForgeCredentialRecord(
                id=10,
                name="acme-gh-app",
                forge="github",
                auth_kind="github_app",
                api_base_url="https://ghe.acme.example/api/v3",
                github_app_id=101,
                github_app_installation_id=202,
                github_app_private_key_env="GH_APP_KEY",
            )
        )
        gl_profile = store.add_forge_credential(
            ForgeCredentialRecord(
                id=11,
                name="acme-gl-pat",
                forge="gitlab",
                auth_kind="pat",
                token_env="GL_TOKEN",
            )
        )

        # Manual repo with explicit inline PAT must NOT be hijacked;
        # already-owned repo with manual github_app_id must keep manual override.
        await store.create_repo(
            forge="github",
            slug="acme-org/manual",
            token_env="MANUAL_TOKEN",
            clone_url="https://ghe.acme.example/acme-org/manual.git",
        )

        wh_pat = "ghp_least_priv_webhook_pat_777"
        wh_secret = "whsec_discovery_secret_999"
        minted_tokens = ["ghs_install_tok_first_111", "ghs_install_tok_rotated_222"]
        mint_calls = 0
        seen_jwt_headers: list[str] = []
        seen_repo_auths: list[str] = []
        seen_hook_auths: list[str] = []
        fail_first_org_call = {"active": True}

        def _token_handler(request: httpx.Request) -> httpx.Response:
            nonlocal mint_calls
            assert str(request.url) == "https://ghe.acme.example/api/v3/app/installations/202/access_tokens"
            auth = request.headers.get("authorization", "")
            assert auth.startswith("Bearer ")
            seen_jwt_headers.append(auth[7:])
            tok = minted_tokens[min(mint_calls, len(minted_tokens) - 1)]
            mint_calls += 1
            return httpx.Response(
                201,
                json={"token": tok, "expires_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z")},
            )

        async def _forge_handler(request: httpx.Request) -> httpx.Response:
            assert request.url.host == "ghe.acme.example"
            auth = request.headers.get("authorization", "")
            path = request.url.path
            if path == "/api/v3/orgs/acme-org/repos":
                seen_repo_auths.append(auth)
                if fail_first_org_call["active"]:
                    fail_first_org_call["active"] = False
                    return httpx.Response(401, json={"message": f"Bad token {minted_tokens[0]}"})
                return httpx.Response(
                    200,
                    json=[
                        {
                            "full_name": "acme-org/svc-app",
                            "default_branch": "main",
                            "clone_url": "https://ghe.acme.example/acme-org/svc-app.git",
                            "archived": False,
                            "topics": ["eidos"],
                        },
                        {
                            "full_name": "acme-org/manual",
                            "default_branch": "main",
                            "clone_url": "https://ghe.acme.example/acme-org/manual.git",
                            "archived": False,
                            "topics": ["eidos"],
                        },
                    ],
                )
            if path.endswith("/contents/eidos"):
                return httpx.Response(200, json=[])
            if path.endswith("/hooks") and request.method == "GET":
                seen_hook_auths.append(auth)
                return httpx.Response(200, json=[])
            if path.endswith("/hooks") and request.method == "POST":
                seen_hook_auths.append(auth)
                return httpx.Response(201, json={"id": 1})
            return httpx.Response(404)

        host_env = {
            "GH_APP_KEY": pem_text,
            "GH_WH_TOKEN": wh_pat,
            "GH_WH_SECRET": wh_secret,
            "GL_TOKEN": "glpat_123",
        }
        allowed_envs = frozenset(host_env.keys())
        token_mgr = GitHubAppTokenManager(
            http_client=httpx.Client(transport=httpx.MockTransport(_token_handler)),
            allowed_secret_envs=allowed_envs,
            host_env=host_env,
            clock=lambda: now,
        )
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(_forge_handler)) as async_http:
                gh_client = GitHubDiscoveryClient(http_client=async_http)
                gl_client = GitLabDiscoveryClient(http_client=async_http)
                runner = DiscoveryRunner(
                    state_store=store,
                    github_client=gh_client,
                    gitlab_client=gl_client,
                    allowed_secret_envs=allowed_envs,
                    host_env=host_env,
                    github_app_token_manager=token_mgr,
                )

                # 1. Source with github_app profile (api_base_url omitted -> inherited from profile) + dedicated webhook_token_env
                src_with_wh_pat = store.add_discovery_source(
                    DiscoverySourceRecord(
                        id=1,
                        forge="github",
                        org_or_group="acme-org",
                        api_base_url=None,
                        credential_profile_id=gh_profile.id,
                        webhook_token_env="GH_WH_TOKEN",
                        webhook_secret_env="GH_WH_SECRET",
                        auto_provision_webhook=True,
                    )
                )
                # Pre-warm token cache so the first discovery 401 exercises cached-token invalidation & single retry
                from factory_core.security import GitHubAppAuthConfig

                warm_cfg = GitHubAppAuthConfig(
                    app_id=101,
                    installation_id=202,
                    private_key_env="GH_APP_KEY",
                )
                warmed_tok, warmed_from_cache = token_mgr.get_installation_token(
                    warm_cfg,
                    api_base_url="https://ghe.acme.example/api/v3",
                )
                assert warmed_tok == minted_tokens[0] and warmed_from_cache is False

                res1 = await runner.sync_source(src_with_wh_pat)
                assert res1.error is None, res1.error
                assert res1.registered == 1
                assert res1.webhooks_created == 1
                assert mint_calls == 2  # Initial token + single 401 refresh retry
                assert seen_repo_auths == [
                    f"Bearer {minted_tokens[0]}",
                    f"Bearer {minted_tokens[1]}",
                ]
                # Webhook calls strictly used least-privilege webhook_token_env, NOT the App token!
                assert seen_hook_auths == [f"Bearer {wh_pat}", f"Bearer {wh_pat}"]

                # Newly registered repo propagates credential_profile_id with token_env=None
                svc_repo = next((r for r in store._repos.values() if r.slug == "acme-org/svc-app"), None)
                assert svc_repo is not None
                assert svc_repo.credential_profile_id == gh_profile.id
                assert svc_repo.token_env is None

                # Manual repo stayed untouched
                manual = next((r for r in store._repos.values() if r.slug == "acme-org/manual"), None)
                assert (
                    manual is not None and manual.credential_profile_id is None and manual.token_env == "MANUAL_TOKEN"
                )

                # 2. Missing webhook_token_env fails CLOSED into webhook_error (never falls back to App token!)
                seen_hook_auths.clear()
                src_missing_wh_pat = store.add_discovery_source(
                    DiscoverySourceRecord(
                        id=1,
                        forge="github",
                        org_or_group="acme-org",
                        credential_profile_id=gh_profile.id,
                        webhook_token_env="MISSING_WH_ENV",
                        webhook_secret_env="GH_WH_SECRET",
                        auto_provision_webhook=True,
                    )
                )
                res_bad_wh = await runner.sync_source(src_missing_wh_pat)
                assert res_bad_wh.webhooks_created == 0
                assert res_bad_wh.webhooks_verified == 0
                assert seen_hook_auths == []
                assert res_bad_wh.error is not None and "MISSING_WH_ENV" in res_bad_wh.error

                # 3. Unset webhook_token_env falls back to resolved GitHub App installation token
                src_fallback = store.add_discovery_source(
                    DiscoverySourceRecord(
                        id=1,
                        forge="github",
                        org_or_group="acme-org",
                        credential_profile_id=gh_profile.id,
                        webhook_token_env=None,
                        webhook_secret_env="GH_WH_SECRET",
                        auto_provision_webhook=True,
                    )
                )
                res_fb = await runner.sync_source(src_fallback)
                assert res_fb.error is None
                assert seen_hook_auths == [
                    f"Bearer {minted_tokens[1]}",
                    f"Bearer {minted_tokens[1]}",
                ]

                # 4. Missing profile and forge-mismatched profile fail closed with redacted errors
                src_missing_prof = store.add_discovery_source(
                    DiscoverySourceRecord(id=4, forge="github", org_or_group="acme-org", credential_profile_id=999)
                )
                res_miss = await runner.sync_source(src_missing_prof)
                assert res_miss.error is not None and "999" in res_miss.error

                src_mismatch = store.add_discovery_source(
                    DiscoverySourceRecord(
                        id=5, forge="github", org_or_group="acme-org", credential_profile_id=gl_profile.id
                    )
                )
                res_mm = await runner.sync_source(src_mismatch)
                assert res_mm.error is not None and "forge" in res_mm.error.lower()

                # 5. Redaction sanity: ensure no minted token, JWT, PEM, or webhook token leaked in errors/audits
                combined = repr(res1) + repr(res_bad_wh) + repr(res_fb) + repr(res_miss) + repr(res_mm)
                for secret in (*minted_tokens, *seen_jwt_headers, wh_pat, wh_secret, "BEGIN RSA PRIVATE KEY"):
                    assert secret not in combined
        finally:
            token_mgr.close()

    asyncio.run(_run())


def test_discovery_origin_mismatch_and_per_call_app_token_refresh(tmp_path: Path) -> None:
    """Verify origin mismatch rejects before minting, pagination/eidos/webhook refresh on 401/expiry, and 403 never evicts."""
    import subprocess

    from factory_core.db.types import ForgeCredentialRecord
    from worker_indexer.services.github_app import GitHubAppTokenManager

    key_path = tmp_path / "refresh-app.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key_path)],
        check=True,
        capture_output=True,
    )
    pem_text = key_path.read_text(encoding="utf-8")

    async def _run() -> None:
        now = datetime(2027, 1, 2, 1, 0, 0, tzinfo=UTC)
        store = _new_fake_store(clock=lambda: now)
        await store.update_server_settings(public_api_url="https://index.acme.example")

        ghe_profile = store.add_forge_credential(
            ForgeCredentialRecord(
                id=21,
                name="tenant-ghe-app",
                forge="github",
                auth_kind="github_app",
                api_base_url="https://api.tenant.ghe.com.",
                github_app_id=501,
                github_app_installation_id=602,
                github_app_private_key_env="GH_APP_KEY",
            )
        )
        host_env = {"GH_APP_KEY": pem_text, "GH_WH_SECRET": "whsec_refresh_123"}
        allowed_envs = frozenset(host_env.keys())

        minted_seq = [
            "ghs_tok_1",
            "ghs_tok_2_page2",
            "ghs_tok_3_eidos",
            "ghs_tok_4_hook_get",
            "ghs_tok_5_hook_post",
        ]
        mint_calls = 0
        seen_mint_permissions: list[object] = []

        def _token_handler(request: httpx.Request) -> httpx.Response:
            nonlocal mint_calls
            import orjson

            assert str(request.url) == "https://api.tenant.ghe.com/app/installations/602/access_tokens"
            seen_mint_permissions.append(orjson.loads(request.content).get("permissions"))
            tok = minted_seq[min(mint_calls, len(minted_seq) - 1)]
            mint_calls += 1
            return httpx.Response(
                201,
                json={"token": tok, "expires_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z")},
            )

        page2_failed = {"done": False}
        eidos_failed = {"done": False}
        hook_failed = {"done": False}
        seen_calls: list[tuple[str, str, str]] = []

        async def _forge_handler(request: httpx.Request) -> httpx.Response:
            assert request.url.host == "api.tenant.ghe.com"
            auth = request.headers.get("authorization", "")
            path = request.url.path
            seen_calls.append((request.method, path, auth))

            if path == "/orgs/tenant-org/repos":
                page = request.url.params.get("page", "1")
                if page == "1":
                    return httpx.Response(
                        200,
                        json=[
                            {
                                "full_name": "tenant-org/repo-a",
                                "default_branch": "main",
                                "clone_url": "https://tenant.ghe.com/tenant-org/repo-a.git",
                                "archived": False,
                            }
                        ],
                        headers={
                            "Link": '<https://api.tenant.ghe.com/orgs/tenant-org/repos?per_page=100&page=2>; rel="next"'
                        },
                    )
                if page == "2" and not page2_failed["done"]:
                    page2_failed["done"] = True
                    return httpx.Response(401, json={"message": "expired before page 2"})
                return httpx.Response(
                    200,
                    json=[
                        {
                            "full_name": "tenant-org/repo-b",
                            "default_branch": "main",
                            "clone_url": "https://tenant.ghe.com/tenant-org/repo-b.git",
                            "archived": False,
                        }
                    ],
                )
            if path == "/repos/tenant-org/repo-a/contents/eidos":
                # Repo-level 403 MUST NOT evict cached token
                return httpx.Response(403, json={"message": "Resource not accessible by integration"})
            if path == "/repos/tenant-org/repo-b/contents/eidos":
                if not eidos_failed["done"]:
                    eidos_failed["done"] = True
                    return httpx.Response(401, json={"message": "expired during eidos check"})
                return httpx.Response(200, json=[{"type": "file", "name": "system.md"}])
            if path == "/repos/tenant-org/repo-b/hooks" and request.method == "GET":
                return httpx.Response(200, json=[])
            if path == "/repos/tenant-org/repo-b/hooks" and request.method == "POST":
                if not hook_failed["done"]:
                    hook_failed["done"] = True
                    return httpx.Response(401, json={"message": "expired during webhook POST"})
                return httpx.Response(201, json={"id": 42})
            return httpx.Response(404)

        token_mgr = GitHubAppTokenManager(
            http_client=httpx.Client(transport=httpx.MockTransport(_token_handler)),
            allowed_secret_envs=allowed_envs,
            host_env=host_env,
            clock=lambda: now,
        )
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(_forge_handler)) as async_http:
                runner = DiscoveryRunner(
                    state_store=store,
                    github_client=GitHubDiscoveryClient(http_client=async_http),
                    gitlab_client=GitLabDiscoveryClient(http_client=async_http),
                    allowed_secret_envs=allowed_envs,
                    host_env=host_env,
                    github_app_token_manager=token_mgr,
                    discovery_concurrency=1,
                )

                # 1. Cross-host origin mismatch MUST fail BEFORE minting any token (mint_calls stays 0)
                bad_origin_src = store.add_discovery_source(
                    DiscoverySourceRecord(
                        id=70,
                        forge="github",
                        org_or_group="tenant-org",
                        api_base_url="https://evil.example.com/api/v3",
                        credential_profile_id=ghe_profile.id,
                    )
                )
                bad_res = await runner.sync_source(bad_origin_src)
                assert bad_res.error is not None and "origin" in bad_res.error.lower()
                assert mint_calls == 0

                # 2. Equivalent origin (tenant.ghe.com vs api.tenant.ghe.com.) succeeds and refreshes across:
                #    - page 2 pagination 401 (keeps page 1!)
                #    - repo-a 403 (does NOT evict cached token!)
                #    - repo-b eidos check 401 (refreshes cleanly!)
                #    - repo-b webhook POST 401 when webhook_token_env is unset (refreshes cleanly!)
                equiv_src = store.add_discovery_source(
                    DiscoverySourceRecord(
                        id=71,
                        forge="github",
                        org_or_group="tenant-org",
                        api_base_url="https://tenant.ghe.com",
                        credential_profile_id=ghe_profile.id,
                        webhook_token_env=None,
                        webhook_secret_env="GH_WH_SECRET",
                        auto_provision_webhook=True,
                        require_eidos_dir=True,
                    )
                )
                sync_res = await runner.sync_source(equiv_src)
                assert sync_res.error is not None and "403" in sync_res.error and "repo-a" in sync_res.error
                assert sync_res.discovered == 1
                assert sync_res.registered == 1
                assert sync_res.webhooks_created == 1
                # L-WORKER-2: initial read + page2 read + eidos read + webhook admin GET + webhook admin POST 401 refresh = 5
                # (NOT 6 — repo-a 403 did NOT evict the cached read token!)
                assert mint_calls == 5
                assert seen_mint_permissions == [
                    {"contents": "read"},
                    {"contents": "read"},
                    {"contents": "read"},
                    {"contents": "read", "administration": "write"},
                    {"contents": "read", "administration": "write"},
                ]
                assert (
                    "GET",
                    "/repos/tenant-org/repo-a/contents/eidos",
                    "Bearer ghs_tok_2_page2",
                ) in seen_calls
                assert (
                    "GET",
                    "/repos/tenant-org/repo-b/contents/eidos",
                    "Bearer ghs_tok_2_page2",
                ) in seen_calls
                assert (
                    "GET",
                    "/repos/tenant-org/repo-b/contents/eidos",
                    "Bearer ghs_tok_3_eidos",
                ) in seen_calls
                assert (
                    "POST",
                    "/repos/tenant-org/repo-b/hooks",
                    "Bearer ghs_tok_5_hook_post",
                ) in seen_calls
                # Assert zero token leakage
                assert all(tok not in repr(sync_res) for tok in minted_seq)
        finally:
            token_mgr.close()

    asyncio.run(_run())


def test_discovery_h12_m14_m16_lwrk1_hardening() -> None:
    """Verify H12 (post-listing DB/concurrency errors: deleted source abort, deleted repo skip, error backoff),
    M14 (GitHub secondary 403 rate-limit detection + shared asyncio.Event abort across concurrent fan-out),
    M16 (DNS-resolved IP SSRF validation on discovery HTTP requests), and L-WORKER-1 (strict GitLab project_id validation).
    """
    from sqlalchemy.exc import IntegrityError, NoResultFound, OperationalError

    from worker_indexer.services.discovery import DiscoveredRepo

    async def _run() -> None:
        now = datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC)

        # 1. L-WORKER-1: strict GitLab forge_project_id validation rejects "..", slashes, 0, negative, and bool!
        async def _bad_gl_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "../users/1",
                        "path_with_namespace": "acme/evil",
                        "default_branch": "main",
                        "http_url_to_repo": "https://gitlab.example.com/acme/evil.git",
                        "archived": False,
                    }
                ],
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(_bad_gl_handler)) as gl_http:
            gl = GitLabDiscoveryClient(gl_http)
            with pytest.raises(ForgeDiscoveryError, match="Invalid GitLab project ID"):
                await gl.list_repos(
                    DiscoverySourceRecord(
                        id=1, forge="gitlab", org_or_group="acme", api_base_url="https://gitlab.example.com"
                    ),
                    headers={},
                    redact_secrets=(),
                )
            for bad_id in ("../1", "1/2", "0", "-5", "abc"):
                with pytest.raises(ForgeDiscoveryError, match="Invalid GitLab project ID"):
                    gl._project_ref(
                        DiscoveredRepo(
                            forge="gitlab",
                            slug="acme/app",
                            default_branch="main",
                            clone_url="https://gitlab.example.com/acme/app.git",
                            archived=False,
                            forge_project_id=bad_id,
                        )
                    )
            assert (
                gl._project_ref(
                    DiscoveredRepo(
                        forge="gitlab",
                        slug="acme/app",
                        default_branch="main",
                        clone_url="https://gitlab.example.com/acme/app.git",
                        archived=False,
                        forge_project_id="42",
                    )
                )
                == "42"
            )

        # 2. M14: GitHub secondary 403 rate limit (no Retry-After / X-RateLimit-Remaining: 0) triggers shared abort!
        eidos_hits: list[str] = []

        async def _secondary_rl_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/orgs/rl-org/repos":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "full_name": f"rl-org/repo-{i}",
                            "default_branch": "main",
                            "clone_url": f"https://github.com/rl-org/repo-{i}.git",
                            "archived": False,
                        }
                        for i in range(6)
                    ],
                )
            if path.endswith("/contents/eidos"):
                eidos_hits.append(path)
                return httpx.Response(
                    403,
                    json={"message": "You have exceeded a secondary rate limit. Please wait a few minutes."},
                )
            return httpx.Response(404)

        async def _no_sleep(_d: float) -> None:
            return None

        store_rl = _new_fake_store(clock=lambda: now)
        src_rl = store_rl.add_discovery_source(
            DiscoverySourceRecord(id=1, forge="github", org_or_group="rl-org", require_eidos_dir=True)
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(_secondary_rl_handler)) as rl_http:
            runner_rl = DiscoveryRunner(
                state_store=store_rl,
                github_client=GitHubDiscoveryClient(rl_http, max_retries=0, sleep_fn=_no_sleep),
                gitlab_client=GitLabDiscoveryClient(rl_http, max_retries=0, sleep_fn=_no_sleep),
                discovery_concurrency=1,
                base_backoff_seconds=60,
                max_backoff_seconds=600,
                clock=lambda: now,
                rng=random.Random(0),
            )
            res_rl = await runner_rl.sync_source(src_rl)
            assert res_rl.rate_limited is True
            # Shared asyncio.Event aborted remaining 5 repos immediately after the 1st repo hit secondary rate limit!
            assert len(eidos_hits) == 1
            assert store_rl._discovery_sources[1].next_sync_at is not None
            assert store_rl._discovery_sources[1].sync_failure_count == 1

        # 3. H12: Post-listing DB/concurrency exceptions:
        # (a) Deleted discovery source FK violation -> clean abort without crash
        # (b) Concurrently deleted repo (KeyError / NoResultFound) -> skip repo & continue remaining repos
        # (c) Post-listing SQLAlchemyError -> caught & advances next_sync_at with error backoff!
        class _TwoRepoClient:
            async def list_repos(self, *_a, **_kw):
                return [
                    DiscoveredRepo(
                        forge="github",
                        slug="acme/vanished",
                        default_branch="main",
                        clone_url="https://github.com/acme/vanished.git",
                        archived=False,
                    ),
                    DiscoveredRepo(
                        forge="github",
                        slug="acme/survivor",
                        default_branch="main",
                        clone_url="https://github.com/acme/survivor.git",
                        archived=False,
                    ),
                ]

            async def has_eidos_dir(self, *_a, **_kw):
                return True

            async def ensure_push_webhook(self, *_a, **_kw):
                return "verified"

        # (a) Deleted source FK violation
        store_fk = _new_fake_store(clock=lambda: now)
        src_fk = store_fk.add_discovery_source(
            DiscoverySourceRecord(id=50, forge="github", org_or_group="acme", require_eidos_dir=False)
        )

        class _FakePgFkOrig(Exception):
            sqlstate = "23503"

        async def _raise_source_fk(**_kw):
            raise IntegrityError(
                "INSERT INTO repos",
                {},
                _FakePgFkOrig('violates foreign key constraint "repos_discovery_source_id_fkey"'),
            )

        store_fk.upsert_discovered_repo = _raise_source_fk  # type: ignore[method-assign]
        runner_fk = DiscoveryRunner(
            state_store=store_fk,
            github_client=_TwoRepoClient(),
            gitlab_client=_TwoRepoClient(),
            clock=lambda: now,
        )
        res_fk = await runner_fk.sync_source(src_fk)
        assert res_fk.error is not None and "deleted" in res_fk.error.lower()

        # (b) Concurrently deleted repo (NoResultFound / KeyError) skipped cleanly while survivor registers!
        store_skip = _new_fake_store(clock=lambda: now)
        src_skip = store_skip.add_discovery_source(
            DiscoverySourceRecord(id=51, forge="github", org_or_group="acme", require_eidos_dir=False)
        )
        orig_upsert = store_skip.upsert_discovered_repo

        async def _skip_vanished(**kwargs):
            if kwargs["slug"] == "acme/vanished":
                raise NoResultFound("repo deleted mid-upsert")
            return await orig_upsert(**kwargs)

        store_skip.upsert_discovered_repo = _skip_vanished  # type: ignore[method-assign]
        runner_skip = DiscoveryRunner(
            state_store=store_skip,
            github_client=_TwoRepoClient(),
            gitlab_client=_TwoRepoClient(),
            clock=lambda: now,
        )
        res_skip = await runner_skip.sync_source(src_skip)
        assert res_skip.error is None
        assert res_skip.registered == 1

        # (c) Post-listing SQLAlchemyError advances next_sync_at with error backoff!
        store_err = _new_fake_store(clock=lambda: now)
        src_err = store_err.add_discovery_source(
            DiscoverySourceRecord(id=52, forge="github", org_or_group="acme", require_eidos_dir=False)
        )

        async def _raise_db_err(**_kw):
            raise OperationalError("INSERT", {}, Exception("connection reset"))

        store_err.upsert_discovered_repo = _raise_db_err  # type: ignore[method-assign]
        runner_err = DiscoveryRunner(
            state_store=store_err,
            github_client=_TwoRepoClient(),
            gitlab_client=_TwoRepoClient(),
            base_backoff_seconds=60,
            max_backoff_seconds=600,
            clock=lambda: now,
            rng=random.Random(0),
        )
        res_err = await runner_err.sync_source(src_err)
        assert res_err.error is not None and "connection reset" in res_err.error
        updated_err_src = store_err._discovery_sources[52]
        assert updated_err_src.sync_failure_count == 1
        assert updated_err_src.next_sync_at is not None
        assert (updated_err_src.next_sync_at - now).total_seconds() >= 60

        # 4. M16: DNS-resolved IP SSRF validation blocks metadata / private / loopback IPs on discovery HTTP requests!
        import socket

        def _rebind_to_metadata(host: str, port: int, **_kw):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

        async def _should_not_run(_req: httpx.Request) -> httpx.Response:
            raise AssertionError("HTTP request should have been blocked by DNS SSRF check!")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_should_not_run)) as ssrf_http:
            gh_ssrf = GitHubDiscoveryClient(ssrf_http, dns_resolver=_rebind_to_metadata)
            with pytest.raises(ForgeDiscoveryError, match="SSRF"):
                await gh_ssrf.list_repos(
                    DiscoverySourceRecord(id=99, forge="github", org_or_group="acme"),
                    headers={},
                    redact_secrets=(),
                )

    asyncio.run(_run())
