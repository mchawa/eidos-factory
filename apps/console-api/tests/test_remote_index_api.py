"""Tests for Remote Index Only mode, /v1/remote-index/* routes, and DB-free index-service config sync."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import orjson
import pytest

from console_api import (
    ConsoleMutationError,
    HttpIndexAdminClient,
    IndexOnlyConsoleController,
    create_console_api_app,
)
from factory_core.contracts.index import IndexServiceError
from factory_core.db import InMemoryFactoryStateStore, seed_factory_defaults
from index_service import IndexSnapshotBuilder, ReadOnlyIndexService, build_index_http_app


@pytest.mark.invariant
def test_remote_index_only_mode_setup_sync_and_rebuild(tmp_path: Path) -> None:
    """Verify INV-CONSOLE-REMOTE-INDEX-MODE-AND-SYNC end-to-end against DB-free index-service."""

    async def _run() -> None:
        env = {
            "FACTORY_API_TOKEN": "admin-secret-token",
            "INDEX_READ_TOKEN": "read-only-token",
            "GITHUB_TOKEN": "ghp_super_secret_raw_value_never_synced",
            "GITHUB_WEBHOOK_SECRET": "whsec_raw_secret_never_synced",
        }
        # 1. Stand up real DB-free index-service ASGI app backed by tmp_path/snapshots
        snapshot_dir = tmp_path / "snapshots"
        builder = IndexSnapshotBuilder(snapshot_dir=snapshot_dir, host_env=env, load_persisted_config=False)
        index_svc = ReadOnlyIndexService(None, snapshot_builder=builder)
        index_app = build_index_http_app(
            index_svc,
            snapshot_builder=builder,
            host_env=env,
        )

        # 2. Verify INDEX_READ_TOKEN is strictly rejected (403) on PUT /v1/admin/config
        bad_admin_client = HttpIndexAdminClient(
            "http://index.local",
            api_token_env="INDEX_READ_TOKEN",
            host_env=env,
            transport=httpx.ASGITransport(app=index_app),
        )
        with pytest.raises(Exception) as exc_info:
            await bad_admin_client.push_admin_config({"enable_embeddings": False, "repos": []})
        assert getattr(exc_info.value, "status_code", None) == 403

        # 3. Wire Console API in Temporal-free Remote Index Only mode with real HttpIndexAdminClient
        store = InMemoryFactoryStateStore()
        await seed_factory_defaults(store, deployment_mode="index_only")
        admin_client = HttpIndexAdminClient(
            "http://index.local",
            api_token_env="FACTORY_API_TOKEN",
            host_env=env,
            transport=httpx.ASGITransport(app=index_app),
        )
        console_app = create_console_api_app(
            store=store,
            controller=IndexOnlyConsoleController(),
            index_admin_client=admin_client,
            default_deployment_mode="index_only",
            host_env=env,
        )
        headers = {"Authorization": "Bearer admin-secret-token", "X-Factory-Actor": "ops-admin"}

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=console_app), base_url="http://console.local"
        ) as client:
            # Healthz & setup status advertise index_only mode
            health = await client.get("/healthz")
            assert health.status_code == 200
            assert health.json()["deployment_mode"] == "index_only"
            assert health.json()["index_service_configured"] is True

            status = await client.get("/v1/setup/status", headers=headers)
            assert status.status_code == 200
            assert status.json()["setup_completed"] is False
            assert status.json()["deployment_mode"] == "index_only"
            assert status.json()["index_service_configured"] is True

            # Complete setup in index_only mode WITHOUT any LLM provider, API key, or model
            setup_resp = await client.post(
                "/v1/setup/complete",
                headers=headers,
                json={
                    "factory_name": "Acme Remote Index",
                    "deployment_mode": "index_only",
                    "repository": {
                        "slug": "acme/payments",
                        "forge": "github",
                        "default_branch": "main",
                        "token_env": "GITHUB_TOKEN",
                        "webhook_secret_env": "GITHUB_WEBHOOK_SECRET",
                        "index_enabled": True,
                        "index_history_depth": 250,
                        "index_max_snapshots": 3,
                    },
                    "remote_index_config": {
                        "enable_embeddings": False,
                        "history_depth": 500,
                        "max_snapshots": 5,
                        "poll_interval_seconds": 0,
                        "public_url": "https://index.acme.internal/",
                    },
                },
            )
            assert setup_resp.status_code == 200, setup_resp.text
            setup_body = setup_resp.json()
            assert setup_body["setup_completed"] is True
            assert setup_body["settings"]["deployment_mode"] == "index_only"
            assert setup_body["settings"]["remote_index_config"]["public_url"] == "https://index.acme.internal"
            assert setup_body["provider"] is None
            assert setup_body["index_sync"]["synced"] is True
            repo_id = setup_body["repository"]["id"]
            assert setup_body["repository"]["index_enabled"] is True
            assert setup_body["repository"]["index_history_depth"] == 250
            assert setup_body["repository"]["index_max_snapshots"] == 3

            # Verify DB-free index-service persisted sanitized admin_config.json with env-var refs ONLY
            cfg_file = snapshot_dir / "admin_config.json"
            assert cfg_file.is_file()
            raw_cfg_text = cfg_file.read_text(encoding="utf-8")
            assert "ghp_super_secret_raw_value_never_synced" not in raw_cfg_text
            assert "whsec_raw_secret_never_synced" not in raw_cfg_text
            assert "GITHUB_TOKEN" in raw_cfg_text
            assert "GITHUB_WEBHOOK_SECRET" in raw_cfg_text
            parsed_cfg = orjson.loads(raw_cfg_text)
            assert len(parsed_cfg["repos"]) == 1
            assert parsed_cfg["repos"][0]["repo_id"] == repo_id
            assert parsed_cfg["repos"][0]["slug"] == "acme/payments"

            # Verify Temporal workflow mutations fail cleanly with 503 via IndexOnlyConsoleController
            wave_resp = await client.post("/v1/waves/run", headers=headers, json={"repo_id": repo_id})
            assert wave_resp.status_code == 503
            archive_resp = await client.post("/v1/maintenance/archive", headers=headers, json={"repo_id": repo_id})
            assert archive_resp.status_code == 503

            # GET /v1/remote-index merges PostgreSQL repos + live index-service snapshot status
            ri_resp = await client.get("/v1/remote-index", headers=headers)
            assert ri_resp.status_code == 200
            ri_body = ri_resp.json()
            assert ri_body["deployment_mode"] == "index_only"
            assert ri_body["index_service_reachable"] is True
            assert ri_body["settings"]["public_url"] == "https://index.acme.internal"
            assert len(ri_body["repos"]) == 1
            assert ri_body["repos"][0]["slug"] == "acme/payments"
            assert ri_body["repos"][0]["snapshot"] is not None
            assert ri_body["repos"][0]["snapshot"]["snapshot_count"] == 0

            # Register a second repo via POST /v1/repos and verify automatic sync to index-service
            second_repo_resp = await client.post(
                "/v1/repos",
                headers=headers,
                json={
                    "slug": "acme/billing",
                    "forge": "gitlab",
                    "default_branch": "main",
                    "index_enabled": True,
                    "index_history_depth": 100,
                    "index_max_snapshots": 4,
                },
            )
            assert second_repo_resp.status_code == 201
            second_repo_id = second_repo_resp.json()["id"]
            assert len(builder.list_repos()) == 2

            # Update per-repo index settings via PUT /v1/repos/{id}
            upd_repo = await client.put(
                f"/v1/repos/{second_repo_id}",
                headers=headers,
                json={"index_enabled": False, "index_history_depth": None},
            )
            assert upd_repo.status_code == 200
            assert upd_repo.json()["index_enabled"] is False
            assert upd_repo.json()["index_history_depth"] is None
            synced_second = builder.get_repo(second_repo_id)
            assert synced_second is not None
            assert synced_second.index_enabled is False

            # Update global remote-index settings via PUT /v1/remote-index/settings
            upd_settings = await client.put(
                "/v1/remote-index/settings",
                headers=headers,
                json={
                    "enable_embeddings": True,
                    "history_depth": 300,
                    "max_snapshots": 8,
                    "poll_interval_seconds": 60,
                    "public_url": "https://index.acme.com",
                },
            )
            assert upd_settings.status_code == 200
            assert upd_settings.json()["settings"]["enable_embeddings"] is True
            assert upd_settings.json()["sync"]["synced"] is True
            assert builder.enable_embeddings is True
            assert builder.history_depth == 300
            assert builder.max_snapshots == 8
            assert builder.poll_interval_seconds == 60

            # Manual POST /v1/remote-index/sync pushes config and records audit event
            sync_resp = await client.post("/v1/remote-index/sync", headers=headers)
            assert sync_resp.status_code == 200
            assert sync_resp.json()["synced"] is True

            # Delete second repo and verify sync removes it from index-service
            del_resp = await client.delete(f"/v1/repos/{second_repo_id}", headers=headers)
            assert del_resp.status_code == 200
            assert builder.get_repo(second_repo_id) is None

            # Verify audit trail recorded setup, settings update, and manual sync
            audits = await client.get("/v1/audit-events", headers=headers)
            assert audits.status_code == 200
            event_types = {ev["event_type"] for ev in audits.json()["items"]}
            assert "setup_completed" in event_types
            assert "remote_index_settings_updated" in event_types
            assert "remote_index_config_synced" in event_types

    asyncio.run(_run())


def test_remote_index_rebuild_and_validation_edges() -> None:
    """Verify /v1/remote-index/repos/{id}/rebuild auditing, 503 when unconfigured, and validation errors."""

    class _StubIndexAdminClient:
        def __init__(self) -> None:
            self.pushed: list[dict[str, Any]] = []
            self.rebuilds: list[tuple[int, str | None, str | None, bool]] = []

        async def get_admin_config(self) -> dict[str, Any]:
            return {"enable_embeddings": False, "embeddings": {"enabled": False, "ready": False}, "repo_statuses": []}

        async def push_admin_config(self, payload: Mapping[str, Any]) -> dict[str, Any]:
            self.pushed.append(dict(payload))
            return {"ok": True}

        async def trigger_rebuild(
            self,
            repo_id: int,
            *,
            sha: str | None = None,
            branch: str | None = None,
            wait: bool = False,
        ) -> dict[str, Any]:
            self.rebuilds.append((repo_id, sha, branch, wait))
            return {"status": "queued", "repo_id": repo_id, "requested_sha": sha, "manifest": None}

    async def _run() -> None:
        env = {"FACTORY_API_TOKEN": "tok-1"}
        store = InMemoryFactoryStateStore()
        await seed_factory_defaults(store, deployment_mode="full")
        repo = await store.register_repo("acme/demo", "github", default_branch="main")
        stub = _StubIndexAdminClient()

        app = create_console_api_app(
            store=store,
            controller=IndexOnlyConsoleController(),
            index_admin_client=stub,
            host_env=env,
        )
        headers = {"Authorization": "Bearer tok-1", "X-Factory-Actor": "alice"}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console.local") as client:
            # Unauthorized rejected
            assert (await client.get("/v1/remote-index")).status_code == 401
            assert (await client.put("/v1/remote-index/settings", json={})).status_code == 401
            assert (await client.post("/v1/remote-index/sync")).status_code == 401
            assert (await client.post(f"/v1/remote-index/repos/{repo.id}/rebuild")).status_code == 401

            # Validation errors
            bad_url = await client.put(
                "/v1/remote-index/settings",
                headers=headers,
                json={"public_url": "https://user:pass@index.example.com"},
            )
            assert bad_url.status_code == 400
            bad_mode = await client.put(
                "/v1/remote-index/settings",
                headers=headers,
                json={"deployment_mode": "invalid"},
            )
            assert bad_mode.status_code == 400
            assert (
                await client.post("/v1/remote-index/repos/9999/rebuild", headers=headers, json={})
            ).status_code == 404

            # Trigger rebuild
            rb = await client.post(
                f"/v1/remote-index/repos/{repo.id}/rebuild",
                headers=headers,
                json={"branch": "main", "wait": False},
            )
            assert rb.status_code == 202
            assert stub.rebuilds == [(repo.id, None, "main", False)]

            # Audit event persisted
            audits = await client.get(
                "/v1/audit-events", headers=headers, params={"event_type": "remote_index_rebuild_triggered"}
            )
            assert audits.status_code == 200
            assert len(audits.json()["items"]) == 1
            assert audits.json()["items"][0]["payload"]["repo_id"] == repo.id

        # Unconfigured index_admin_client returns 503 on sync & rebuild, and clean 200 on GET /v1/remote-index
        app_unconfigured = create_console_api_app(
            store=store,
            controller=IndexOnlyConsoleController(),
            index_admin_client=None,
            host_env=env,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_unconfigured), base_url="http://console.local"
        ) as client:
            ri = await client.get("/v1/remote-index", headers=headers)
            assert ri.status_code == 200
            assert ri.json()["index_service_configured"] is False
            assert (await client.post("/v1/remote-index/sync", headers=headers)).status_code == 503
            assert (
                await client.post(f"/v1/remote-index/repos/{repo.id}/rebuild", headers=headers, json={})
            ).status_code == 503

    asyncio.run(_run())


def test_index_only_controller_and_http_index_admin_client_branches() -> None:
    """Cover all 5 IndexOnlyConsoleController 503 methods and all HttpIndexAdminClient happy/error branches."""

    async def _run() -> None:
        controller = IndexOnlyConsoleController()

        with pytest.raises(ConsoleMutationError) as exc1:
            await controller.start_ticket_workflow(
                workflow_id="wf-1",
                repo_id=1,
                ticket_id=1,
                mode="planned",
                title="Test",
                body="Body",
                provider="anthropic",
                model="claude-sonnet-4-6",
                priority=100,
                file_paths=("src/a.py",),
            )
        assert exc1.value.status_code == 503

        with pytest.raises(ConsoleMutationError) as exc2:
            await controller.signal_spec_approval(
                repo_id=1,
                ticket_id=1,
                pr_number=10,
                approver="alice",
                contract_hash="a" * 64,
            )
        assert exc2.value.status_code == 503

        with pytest.raises(ConsoleMutationError) as exc3:
            await controller.cancel_ticket_workflow(repo_id=1, ticket_id=1, attempts=1)
        assert exc3.value.status_code == 503

        with pytest.raises(ConsoleMutationError) as exc4:
            await controller.trigger_delta_archive(repo_id=1, repo_slug="acme/demo", keep_recent=10)
        assert exc4.value.status_code == 503

        with pytest.raises(ConsoleMutationError) as exc5:
            await controller.trigger_wave_merge(repo_id=1, repo_slug="acme/demo")
        assert exc5.value.status_code == 503

        # HttpIndexAdminClient: missing token fails closed with 503
        no_tok_client = HttpIndexAdminClient("http://index.local", host_env={})
        with pytest.raises(IndexServiceError) as exc_tok:
            await no_tok_client.get_admin_config()
        assert exc_tok.value.status_code == 503

        # HttpIndexAdminClient transport error -> 502
        def _connect_err(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        err_client = HttpIndexAdminClient(
            "http://index.local",
            host_env={"FACTORY_API_TOKEN": "tok"},
            transport=httpx.MockTransport(_connect_err),
        )
        with pytest.raises(IndexServiceError) as exc_net:
            await err_client.get_admin_config()
        assert exc_net.value.status_code == 502
        assert "unreachable" in exc_net.value.public_message.lower()

        # HttpIndexAdminClient response cases: JSON error, non-JSON error, 3xx status, invalid JSON, non-dict JSON, happy paths
        seen_requests: list[tuple[str, str, bytes, str | None]] = []
        mode = {"case": "get_ok"}

        def _handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append(
                (request.method, request.url.path, request.content, request.headers.get("Authorization"))
            )
            c = mode["case"]
            if c == "get_ok":
                return httpx.Response(200, json={"enable_embeddings": False, "repo_statuses": []})
            if c == "rebuild_ok":
                return httpx.Response(200, json={"status": "built", "repo_id": 7})
            if c == "err_json":
                return httpx.Response(422, json={"error": "invalid repo config"})
            if c == "err_non_json":
                return httpx.Response(503, content=b"Service Unavailable")
            if c == "err_redirect":
                return httpx.Response(302, content=b"")
            if c == "invalid_json":
                return httpx.Response(200, content=b"{bad-json")
            if c == "non_dict_json":
                return httpx.Response(200, json=["not", "a", "dict"])
            return httpx.Response(500, text="unexpected")

        client = HttpIndexAdminClient(
            "http://index.local/",
            host_env={"FACTORY_API_TOKEN": "admin-tok"},
            transport=httpx.MockTransport(_handler),
        )

        # get_admin_config happy path
        cfg = await client.get_admin_config()
        assert cfg == {"enable_embeddings": False, "repo_statuses": []}
        assert seen_requests[-1][:2] == ("GET", "/v1/admin/config")
        assert seen_requests[-1][3] == "Bearer admin-tok"

        # trigger_rebuild with sha, branch, wait=True and with default args
        mode["case"] = "rebuild_ok"
        rb_full = await client.trigger_rebuild(7, sha="deadbeef", branch="main", wait=True)
        assert rb_full["status"] == "built"
        assert seen_requests[-1][:2] == ("POST", "/v1/repos/7/index-snapshot/rebuild")
        assert orjson.loads(seen_requests[-1][2]) == {"wait": True, "sha": "deadbeef", "branch": "main"}

        await client.trigger_rebuild(7)
        assert orjson.loads(seen_requests[-1][2]) == {"wait": False}

        # Non-2xx with JSON {"error": "..."}
        mode["case"] = "err_json"
        with pytest.raises(IndexServiceError) as exc_422:
            await client.push_admin_config({"repos": []})
        assert exc_422.value.status_code == 422
        assert exc_422.value.public_message == "invalid repo config"

        # Non-2xx with non-JSON body
        mode["case"] = "err_non_json"
        with pytest.raises(IndexServiceError) as exc_503:
            await client.get_admin_config()
        assert exc_503.value.status_code == 503
        assert "HTTP 503" in exc_503.value.public_message

        # Non-2xx outside 400..599 maps to 502
        mode["case"] = "err_redirect"
        with pytest.raises(IndexServiceError) as exc_302:
            await client.get_admin_config()
        assert exc_302.value.status_code == 502

        # 200 with invalid JSON -> 502
        mode["case"] = "invalid_json"
        with pytest.raises(IndexServiceError) as exc_inv:
            await client.get_admin_config()
        assert exc_inv.value.status_code == 502

        # 200 with non-dict JSON -> 502
        mode["case"] = "non_dict_json"
        with pytest.raises(IndexServiceError) as exc_list:
            await client.get_admin_config()
        assert exc_list.value.status_code == 502

    asyncio.run(_run())


def test_settings_sync_unreachable_index_and_payload_validation() -> None:
    """Cover PUT /v1/settings mode/remote_index_config sync, unreachable GET /v1/remote-index, and validation errors."""

    class _FlakyIndexAdminClient:
        def __init__(self) -> None:
            self.fail_get = False
            self.fail_push = False
            self.fail_rebuild = False
            self.rebuild_status = "built"
            self.pushes: list[dict[str, Any]] = []

        async def get_admin_config(self) -> dict[str, Any]:
            if self.fail_get:
                raise IndexServiceError(
                    "connect timeout",
                    status_code=502,
                    public_message="Index service unreachable.",
                )
            return {"enable_embeddings": False, "embeddings": {"enabled": False, "ready": False}, "repo_statuses": []}

        async def push_admin_config(self, payload: Mapping[str, Any]) -> dict[str, Any]:
            self.pushes.append(dict(payload))
            if self.fail_push:
                raise IndexServiceError(
                    "upstream 502",
                    status_code=502,
                    public_message="Index service unreachable.",
                )
            return {"ok": True}

        async def trigger_rebuild(
            self,
            repo_id: int,
            *,
            sha: str | None = None,
            branch: str | None = None,
            wait: bool = False,
        ) -> dict[str, Any]:
            if self.fail_rebuild:
                raise IndexServiceError(
                    "rebuild queue full",
                    status_code=429,
                    public_message="Rebuild queue full.",
                )
            return {"status": self.rebuild_status, "repo_id": repo_id, "sha": sha, "branch": branch, "wait": wait}

    async def _run() -> None:
        env = {"FACTORY_API_TOKEN": "tok-val"}
        store = InMemoryFactoryStateStore()
        await seed_factory_defaults(store, deployment_mode="full")
        repo = await store.register_repo("acme/core", "github", default_branch="main")
        flaky = _FlakyIndexAdminClient()

        app = create_console_api_app(
            store=store,
            controller=IndexOnlyConsoleController(),
            index_admin_client=flaky,
            host_env=env,
        )
        headers = {"Authorization": "Bearer tok-val", "X-Factory-Actor": "ops"}

        # Lifespan startup sync pushes initial config cleanly (and suppresses errors fail-open)
        async with app.router.lifespan_context(app):
            await asyncio.sleep(0.05)
        assert len(flaky.pushes) >= 1

        flaky.pushes.clear()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://console.local") as client:
            # 1. PUT /v1/settings updates deployment_mode & remote_index_config and triggers sync
            put_ok = await client.put(
                "/v1/settings",
                headers=headers,
                json={
                    "deployment_mode": "index_only",
                    "remote_index_config": {
                        "enable_embeddings": True,
                        "history_depth": 400,
                        "max_snapshots": 6,
                        "poll_interval_seconds": 120,
                        "public_url": "https://index.acme.internal/",
                    },
                },
            )
            assert put_ok.status_code == 200, put_ok.text
            assert put_ok.json()["deployment_mode"] == "index_only"
            assert put_ok.json()["remote_index_config"]["history_depth"] == 400
            assert put_ok.json()["remote_index_config"]["public_url"] == "https://index.acme.internal"
            assert len(flaky.pushes) == 1

            # Fail-open: PUT /v1/settings still returns 200 even if index-service push fails
            flaky.fail_push = True
            put_failopen = await client.put(
                "/v1/settings",
                headers=headers,
                json={"deployment_mode": "full", "remote_index_config": {"history_depth": 500}},
            )
            assert put_failopen.status_code == 200
            assert put_failopen.json()["deployment_mode"] == "full"
            assert put_failopen.json()["remote_index_config"]["history_depth"] == 500
            assert len(flaky.pushes) == 2

            # Manual POST /v1/remote-index/sync propagates upstream IndexServiceError (502)
            sync_err = await client.post("/v1/remote-index/sync", headers=headers)
            assert sync_err.status_code == 502
            flaky.fail_push = False

            # Invalid PUT /v1/settings payloads
            assert (
                await client.put("/v1/settings", headers=headers, json={"deployment_mode": "bogus"})
            ).status_code == 400
            assert (
                await client.put("/v1/settings", headers=headers, json={"remote_index_config": ["bad"]})
            ).status_code == 400

            # 2. GET /v1/remote-index when index-service is unreachable returns 200 with index_service_reachable=False
            flaky.fail_get = True
            ri_down = await client.get("/v1/remote-index", headers=headers)
            assert ri_down.status_code == 200
            ri_down_body = ri_down.json()
            assert ri_down_body["index_service_configured"] is True
            assert ri_down_body["index_service_reachable"] is False
            assert ri_down_body["index_service_error"] == "Index service unreachable."
            assert ri_down_body["repos"][0]["snapshot"] is None
            flaky.fail_get = False

            # 3. Invalid payloads on /v1/repos (POST & PUT) for index_enabled, index_history_depth, index_max_snapshots
            for bad_fields in (
                {"index_enabled": "yes"},
                {"index_enabled": 1},
                {"index_history_depth": True},
                {"index_history_depth": 0},
                {"index_history_depth": 100_001},
                {"index_history_depth": "bad"},
                {"index_max_snapshots": True},
                {"index_max_snapshots": 0},
                {"index_max_snapshots": 101},
                {"index_max_snapshots": "bad"},
            ):
                post_bad = await client.post(
                    "/v1/repos",
                    headers=headers,
                    json={"slug": "acme/invalid", "forge": "github", **bad_fields},
                )
                assert post_bad.status_code == 400, (bad_fields, post_bad.text)
                put_bad = await client.put(f"/v1/repos/{repo.id}", headers=headers, json=bad_fields)
                assert put_bad.status_code == 400, (bad_fields, put_bad.text)

            # Clearing index_max_snapshots with null / blank string on PUT /v1/repos/{id}
            set_snap = await client.put(f"/v1/repos/{repo.id}", headers=headers, json={"index_max_snapshots": 7})
            assert set_snap.status_code == 200 and set_snap.json()["index_max_snapshots"] == 7
            clr_snap = await client.put(f"/v1/repos/{repo.id}", headers=headers, json={"index_max_snapshots": None})
            assert clr_snap.status_code == 200 and clr_snap.json()["index_max_snapshots"] is None

            # 4. Invalid payloads on PUT /v1/remote-index/settings
            for bad_ri in (
                {"enable_embeddings": "yes"},
                {"history_depth": True},
                {"history_depth": 0},
                {"history_depth": 100_001},
                {"max_snapshots": False},
                {"max_snapshots": 0},
                {"max_snapshots": 101},
                {"poll_interval_seconds": True},
                {"poll_interval_seconds": -1},
                {"poll_interval_seconds": 86_401},
                {"public_url": 123},
                {"public_url": "ftp://index.acme.com"},
                {"public_url": "https://index.acme.com\nheader: x"},
                {"public_url": "https://" + ("a" * 500) + ".com"},
            ):
                r_bad = await client.put("/v1/remote-index/settings", headers=headers, json=bad_ri)
                assert r_bad.status_code == 400, (bad_ri, r_bad.text)

            # Clearing public_url with None and empty string
            for clear_val in (None, "   "):
                r_clr = await client.put("/v1/remote-index/settings", headers=headers, json={"public_url": clear_val})
                assert r_clr.status_code == 200
                assert r_clr.json()["settings"]["public_url"] is None

            # 5. Rebuild validation errors, upstream error propagation, and synchronous 200 status
            for bad_rb in ({"sha": ""}, {"sha": 123}, {"branch": "   "}, {"branch": 456}, {"wait": "yes"}):
                assert (
                    await client.post(f"/v1/remote-index/repos/{repo.id}/rebuild", headers=headers, json=bad_rb)
                ).status_code == 400

            flaky.fail_rebuild = True
            assert (
                await client.post(f"/v1/remote-index/repos/{repo.id}/rebuild", headers=headers, json={})
            ).status_code == 429
            flaky.fail_rebuild = False

            rb_built = await client.post(
                f"/v1/remote-index/repos/{repo.id}/rebuild",
                headers=headers,
                json={"sha": "abcdef1", "branch": "main", "wait": True},
            )
            assert rb_built.status_code == 200
            assert rb_built.json()["status"] == "built"

            # 6. Setup complete invalid deployment_mode rejected with 400
            bad_setup = await client.post(
                "/v1/setup/complete",
                headers=headers,
                json={"deployment_mode": "unsupported"},
            )
            assert bad_setup.status_code == 400

    asyncio.run(_run())


def test_audit_regressions_cancel_503_sse_delivery_url_validation_and_startup_sync() -> None:
    """Cover Findings #5 (cancel 503), #6 (SSE remote_index_updated), #10 (URL validation), and #14 (pre-setup sync guard)."""

    class _RecordingIndexAdminClient:
        def __init__(self) -> None:
            self.pushes: list[dict[str, Any]] = []

        async def get_admin_config(self) -> dict[str, Any]:
            return {"enable_embeddings": False, "embeddings": {"enabled": False, "ready": False}, "repo_statuses": []}

        async def push_admin_config(self, payload: Mapping[str, Any]) -> dict[str, Any]:
            self.pushes.append(dict(payload))
            return {"ok": True}

        async def trigger_rebuild(
            self,
            repo_id: int,
            *,
            sha: str | None = None,
            branch: str | None = None,
            wait: bool = False,
        ) -> dict[str, Any]:
            return {"status": "queued", "repo_id": repo_id}

    # Finding #10: HttpIndexAdminClient validates base_url eagerly at construction
    for bad_base in (
        "ftp://index.local",
        "https://user:pass@index.local",
        "https://index.local?a=1",
        "https://index.local#frag",
        'https://index.local/"bad',
        "https://index.local\\bad",
    ):
        with pytest.raises(ValueError, match="index_service_url"):
            HttpIndexAdminClient(bad_base, host_env={"FACTORY_API_TOKEN": "tok"})

    async def _run() -> None:
        env = {"FACTORY_API_TOKEN": "tok-audit"}
        headers = {"Authorization": "Bearer tok-audit", "X-Factory-Actor": "ops"}

        # Finding #14: Pre-setup boot with zero repos does NOT wipe headless repos on index-service
        fresh_store = InMemoryFactoryStateStore()
        await seed_factory_defaults(fresh_store, deployment_mode="index_only")
        pre_setup_client = _RecordingIndexAdminClient()
        pre_app = create_console_api_app(
            store=fresh_store,
            controller=IndexOnlyConsoleController(),
            index_admin_client=pre_setup_client,
            default_deployment_mode="index_only",
            host_env=env,
        )
        async with pre_app.router.lifespan_context(pre_app):
            await asyncio.sleep(0.05)
        assert pre_setup_client.pushes == []

        # Once a repo exists (or setup_completed=True), startup sync runs normally
        repo = await fresh_store.register_repo("acme/payments", "github", default_branch="main")
        ticket = await fresh_store.create_ticket(repo_id=repo.id, title="Test cancel 503", body="body", mode="direct")

        sse_app = create_console_api_app(
            store=fresh_store,
            controller=IndexOnlyConsoleController(),
            index_admin_client=pre_setup_client,
            default_deployment_mode="index_only",
            host_env=env,
            sse_heartbeat_seconds=5.0,
            sse_max_events=3,
        )
        async with sse_app.router.lifespan_context(sse_app):
            await asyncio.sleep(0.05)
            assert len(pre_setup_client.pushes) == 1

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=sse_app), base_url="http://console.local"
            ) as client:
                # Finding #5: POST /v1/tickets/{id}/cancel returns 503 (not 500) in index_only mode
                cancel_resp = await client.post(
                    f"/v1/tickets/{ticket.id}/cancel",
                    headers=headers,
                    json={"reason": "operator stop"},
                )
                assert cancel_resp.status_code == 503
                still_open = await fresh_store.fetch_ticket(ticket.id)
                assert still_open is not None and still_open.state != "cancelled"

                # Finding #10: _validate_public_index_url rejects quotes, backslashes, whitespace, ?, #
                for bad_public_url in (
                    'https://index.acme.com/"yaml-break',
                    "https://index.acme.com/'single",
                    "https://index.acme.com/\\slash",
                    "https://index.acme.com/has space",
                    "https://index.acme.com?foo=bar",
                    "https://index.acme.com#frag",
                    "https://@index.acme.com",
                ):
                    r_bad = await client.put(
                        "/v1/remote-index/settings",
                        headers=headers,
                        json={"public_url": bad_public_url},
                    )
                    assert r_bad.status_code == 400, (bad_public_url, r_bad.text)

                # Finding #6: Live SSE stream delivers `event: remote_index_updated` even when store_listener_active=True
                sse_task = asyncio.create_task(client.get("/v1/events/stream", headers=headers))
                await asyncio.sleep(0.05)
                sync_resp = await client.post("/v1/remote-index/sync", headers=headers)
                assert sync_resp.status_code == 200
                sse_resp = await asyncio.wait_for(sse_task, timeout=5.0)
                assert sse_resp.status_code == 200
                assert "event: overview" in sse_resp.text
                assert "event: remote_index_updated" in sse_resp.text
                assert '"source":"manual_sync"' in sse_resp.text

    asyncio.run(_run())
