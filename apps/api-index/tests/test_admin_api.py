"""Admin API tests binding INV-API-ADMIN-BULK-AUDIT-NO-SECRETS."""

from __future__ import annotations

import asyncio
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from fastapi.testclient import TestClient

from api_index import EmbedProxyClient, build_api_index_app
from api_index.services.auth import generate_api_token
from factory_core.storage import FilesystemSnapshotStore

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_tests_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


@pytest.mark.invariant
def test_admin_role_guard_bulk_upsert_audit_and_token_reveal_once(tmp_path: Path) -> None:
    """INV-API-ADMIN-BULK-AUDIT-NO-SECRETS: read token 403, bulk 100+ repos, SSRF/denylist, audit, reveal-once token."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    fs_store.root_dir.mkdir(parents=True, exist_ok=True)

    read_plain, read_prefix, read_hash = generate_api_token("read")
    asyncio.run(
        store.create_api_token(
            name="dev-reader",
            token_prefix=read_prefix,
            token_hash=read_hash,
            role="read",
            scope_mode="all_repos",
        )
    )

    def _embed_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/readyz"
        return httpx.Response(
            200,
            json={
                "enabled": True,
                "ready": True,
                "workers_ready": 2,
                "workers_total": 2,
                "model_id": "harrier-onnx-q",
                "embedding_dim": 1024,
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_embed_handler))
    embed_proxy = EmbedProxyClient(
        base_url="http://svc-embed:8082",
        internal_token="embed-internal-tok",
        http_client=mock_http,
    )
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        embed_proxy=embed_proxy,
        bootstrap_admin_token="bootstrap-admin-secret",
        allowed_secret_envs=frozenset({"GITHUB_TOKEN", "GITHUB_WEBHOOK_SECRET", "GITLAB_TOKEN"}),
    )

    admin_headers = {"Authorization": "Bearer bootstrap-admin-secret", "X-Eidos-Actor": "ops-alice"}
    read_headers = {"Authorization": f"Bearer {read_plain}"}

    with TestClient(app) as client:
        # 1. Read-only token receives 403 on ALL /v1/admin/* endpoints; missing token receives 401
        for method, path in (
            ("GET", "/v1/admin/overview"),
            ("GET", "/v1/admin/repos"),
            ("POST", "/v1/admin/repos"),
            ("POST", "/v1/admin/repos/bulk"),
            ("GET", "/v1/admin/jobs"),
            ("GET", "/v1/admin/tokens"),
            ("POST", "/v1/admin/tokens"),
            ("GET", "/v1/admin/settings"),
            ("PUT", "/v1/admin/settings"),
            ("GET", "/v1/admin/audit"),
        ):
            assert client.request(method, path).status_code == 401
            assert client.request(method, path, headers=read_headers).status_code == 403

        # 2. SSRF & secret-env denylist / ALLOWED_SECRET_ENVS enforcement on POST /v1/admin/repos
        # Rejects file://, local path, IMDSv2, CGNAT, forbidden env vars, and non-allowlisted env vars
        bad_payloads = [
            {"forge": "bare_git", "slug": "acme/local", "clone_url": "/tmp/local-repo"},
            {"forge": "bare_git", "slug": "acme/file", "clone_url": "file:///etc/passwd"},
            {"forge": "bare_git", "slug": "acme/ssrf", "clone_url": "https://100.64.0.1/repo.git"},
            {"forge": "bare_git", "slug": "acme/imds", "clone_url": "https://[fd00:ec2::254]/repo.git"},
            {"forge": "github", "slug": "acme/leak-db", "token_env": "DATABASE_URL"},
            {"forge": "github", "slug": "acme/raw-secret", "token_env": "not-an-env-var"},
            {"forge": "github", "slug": "acme/unlisted", "token_env": "UNLISTED_TOKEN"},
        ]
        for bad in bad_payloads:
            r = client.post("/v1/admin/repos", json=bad, headers=admin_headers)
            assert r.status_code == 400, f"Expected 400 for {bad}, got {r.status_code}: {r.text}"

        # 3. Single repo create + duplicate 409 + get + patch + rebuild + delete
        created_resp = client.post(
            "/v1/admin/repos",
            json={
                "forge": "github",
                "slug": "Acme/Payments",
                "default_branch": "main",
                "token_env": "GITHUB_TOKEN",
                "webhook_secret_env": "GITHUB_WEBHOOK_SECRET",
                "trigger_rebuild": True,
            },
            headers=admin_headers,
        )
        assert created_resp.status_code == 201
        created_repo = created_resp.json()
        assert created_repo["slug"] == "acme/payments"
        assert created_repo["clone_url"] == "https://github.com/acme/payments.git"
        assert created_repo["active_job"]["status"] == "queued"
        repo_id = created_repo["id"]

        # Duplicate -> 409
        dup_resp = client.post(
            "/v1/admin/repos",
            json={"forge": "github", "slug": "acme/payments"},
            headers=admin_headers,
        )
        assert dup_resp.status_code == 409

        # GET & PATCH repo
        assert client.get(f"/v1/admin/repos/{repo_id}", headers=admin_headers).status_code == 200
        patch_resp = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={"default_branch": "develop", "history_depth": 250, "webhook_secret_env": None},
            headers=admin_headers,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["default_branch"] == "develop"
        assert patch_resp.json()["history_depth"] == 250
        assert patch_resp.json()["webhook_secret_env"] is None

        # Explicit rebuild -> 202
        rebuild_resp = client.post(
            f"/v1/admin/repos/{repo_id}/rebuild",
            json={"sha": "abcdef1234567", "priority": 10},
            headers=admin_headers,
        )
        assert rebuild_resp.status_code == 202
        rebuilt_job = rebuild_resp.json()["job"]
        assert rebuilt_job["requested_sha"] == "abcdef1234567"

        # 4. Bulk upsert of 105 repositories with trigger_rebuild=True
        bulk_entries = [
            {
                "forge": "github" if i % 2 == 0 else "gitlab",
                "slug": f"acme/service-{i:03d}",
                "default_branch": "main",
                "token_env": "GITHUB_TOKEN" if i % 2 == 0 else "GITLAB_TOKEN",
            }
            for i in range(105)
        ]
        bulk_resp = client.post(
            "/v1/admin/repos/bulk",
            json={"repos": bulk_entries, "trigger_rebuild": True},
            headers=admin_headers,
        )
        assert bulk_resp.status_code == 200
        bulk_data = bulk_resp.json()
        assert bulk_data["created"] == 105
        assert bulk_data["updated"] == 0
        assert bulk_data["jobs_enqueued"] == 105

        # Re-submitting same bulk batch updates cleanly
        bulk_resp_2 = client.post(
            "/v1/admin/repos/bulk",
            json={"repos": bulk_entries[:3], "trigger_rebuild": False},
            headers=admin_headers,
        )
        assert bulk_resp_2.status_code == 200
        assert bulk_resp_2.json()["created"] == 0
        assert bulk_resp_2.json()["updated"] == 3

        # Bulk rejects >500 items or invalid entries atomically
        assert (
            client.post(
                "/v1/admin/repos/bulk",
                json={"repos": [{"forge": "bare_git", "slug": "acme/bad", "clone_url": "/etc/passwd"}]},
                headers=admin_headers,
            ).status_code
            == 400
        )

        # Paginated/filtered GET /v1/admin/repos
        list_resp = client.get(
            "/v1/admin/repos?q=service-0&forge=github&enabled=true&limit=10&offset=0",
            headers=admin_headers,
        )
        assert list_resp.status_code == 200
        assert len(list_resp.json()["items"]) == 10
        assert list_resp.json()["total"] > 10

        # 5. Jobs list, detail, cancel, and retry
        jobs_resp = client.get(f"/v1/admin/jobs?repo_id={repo_id}&status=queued", headers=admin_headers)
        assert jobs_resp.status_code == 200
        assert jobs_resp.json()["total"] == 2
        assert sorted(j["branch"] for j in jobs_resp.json()["items"]) == ["develop", "main"]
        job_id = jobs_resp.json()["items"][0]["id"]
        assert client.get(f"/v1/admin/jobs/{job_id}", headers=admin_headers).status_code == 200

        # Retry while queued -> 409 Conflict
        assert client.post(f"/v1/admin/jobs/{job_id}/retry", headers=admin_headers).status_code == 409

        # Cancel queued job -> 200, then retry -> 202
        cancel_resp = client.post(
            f"/v1/admin/jobs/{job_id}/cancel",
            json={"reason": "operator pause"},
            headers=admin_headers,
        )
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["job"]["status"] == "cancelled"

        retry_resp = client.post(f"/v1/admin/jobs/{job_id}/retry", headers=admin_headers)
        assert retry_resp.status_code == 202
        assert retry_resp.json()["job"]["status"] == "queued"

        # 6. Scoped API tokens: reject admin + selected_repos (400), reveal-once plaintext_token, revoke
        bad_admin_tok = client.post(
            "/v1/admin/tokens",
            json={"name": "bad-admin", "role": "admin", "scope_mode": "selected_repos", "repo_ids": [repo_id]},
            headers=admin_headers,
        )
        assert bad_admin_tok.status_code == 400

        future_exp = (datetime.now(UTC) + timedelta(days=30)).isoformat()
        tok_resp = client.post(
            "/v1/admin/tokens",
            json={
                "name": "ci-payments",
                "role": "read",
                "scope_mode": "selected_repos",
                "repo_ids": [repo_id],
                "rate_limit_rpm": 60,
                "expires_at": future_exp,
            },
            headers=admin_headers,
        )
        assert tok_resp.status_code == 201
        assert tok_resp.headers["cache-control"] == "no-store"
        tok_data = tok_resp.json()
        plaintext = tok_data["plaintext_token"]
        assert plaintext.startswith("eidos_rk_")
        token_id = tok_data["token"]["id"]
        assert "token_hash" not in tok_data["token"]

        # GET /v1/admin/tokens NEVER exposes plaintext_token or token_hash
        tok_list = client.get("/v1/admin/tokens", headers=admin_headers)
        assert tok_list.status_code == 200
        raw_list_text = tok_list.text
        assert plaintext not in raw_list_text
        assert "token_hash" not in raw_list_text

        # Revoke token
        rev_resp = client.delete(f"/v1/admin/tokens/{token_id}", headers=admin_headers)
        assert rev_resp.status_code == 200
        assert rev_resp.json()["revoked"] is True

        # 7. Settings GET/PUT
        set_get = client.get("/v1/admin/settings", headers=admin_headers)
        assert set_get.status_code == 200
        set_put = client.put(
            "/v1/admin/settings",
            json={
                "enable_embeddings": True,
                "default_history_depth": 750,
                "default_max_snapshots": 10,
                "default_poll_interval_seconds": 180,
                "public_api_url": "https://index.acme.internal",
                "default_rate_limit_rpm": 240,
                "presigned_redirect_enabled": True,
                "presigned_ttl_seconds": 600,
            },
            headers=admin_headers,
        )
        assert set_put.status_code == 200
        assert set_put.json()["default_history_depth"] == 750
        assert set_put.json()["public_api_url"] == "https://index.acme.internal"

        # 8. Overview reflects live storage, embed_service, database, counts, and settings
        overview_resp = client.get("/v1/admin/overview", headers=admin_headers)
        assert overview_resp.status_code == 200
        ov = overview_resp.json()
        assert ov["repos_total"] == 106
        assert ov["storage"]["backend"] == "filesystem"
        assert ov["storage"]["healthy"] is True
        assert ov["embed_service"]["healthy"] is True
        assert ov["embed_service"]["model_id"] == "harrier-onnx-q"
        assert ov["database"]["healthy"] is True
        assert ov["settings"]["default_history_depth"] == 750

        # 9. Delete repo
        del_resp = client.delete(f"/v1/admin/repos/{repo_id}", headers=admin_headers)
        assert del_resp.status_code == 200
        assert del_resp.json() == {"deleted": True, "repo_id": repo_id}

        # 10. Append-only audit log captures every mutation attributed to X-Eidos-Actor and zero plaintext secrets
        audit_resp = client.get("/v1/admin/audit?actor=ops-alice&limit=50", headers=admin_headers)
        assert audit_resp.status_code == 200
        audit_data = audit_resp.json()
        actions = {ev["action"] for ev in audit_data["items"]}
        assert {
            "repo.create",
            "repo.update",
            "repo.rebuild",
            "repo.bulk_upsert",
            "repo.delete",
            "job.cancel",
            "job.retry",
            "token.create",
            "token.revoke",
            "settings.update",
        }.issubset(actions)
        assert plaintext not in audit_resp.text

    asyncio.run(mock_http.aclose())


def test_admin_edge_validation_and_not_found_paths(tmp_path: Path) -> None:
    """Exercise admin 400/404/409 validation branches across repos, jobs, tokens, and settings."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    app = build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="admin-tok")
    headers = {"Authorization": "Bearer admin-tok"}

    with TestClient(app) as client:
        assert client.get("/v1/admin/repos?forge=svn", headers=headers).status_code == 400
        assert client.get("/v1/admin/repos?enabled=maybe", headers=headers).status_code == 400
        assert client.get("/v1/admin/repos/999", headers=headers).status_code == 404
        assert client.patch("/v1/admin/repos/999", json={"enabled": False}, headers=headers).status_code == 404
        assert client.delete("/v1/admin/repos/999", headers=headers).status_code == 404
        assert client.post("/v1/admin/repos/999/rebuild", json={}, headers=headers).status_code == 404

        assert client.get("/v1/admin/jobs?status=unknown", headers=headers).status_code == 400
        assert client.get("/v1/admin/jobs?repo_id=abc", headers=headers).status_code == 400
        assert client.get("/v1/admin/jobs/999", headers=headers).status_code == 404
        assert client.post("/v1/admin/jobs/999/retry", headers=headers).status_code == 404
        assert client.post("/v1/admin/jobs/999/cancel", headers=headers).status_code == 404

        assert client.get("/v1/admin/tokens?include_revoked=bad", headers=headers).status_code == 400
        assert client.delete("/v1/admin/tokens/999", headers=headers).status_code == 404
        assert (
            client.post(
                "/v1/admin/tokens",
                json={"name": "empty-scope", "role": "read", "scope_mode": "selected_repos", "repo_ids": []},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/tokens",
                json={"name": "all-with-ids", "role": "read", "scope_mode": "all_repos", "repo_ids": [1]},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/tokens",
                json={
                    "name": "past-exp",
                    "role": "read",
                    "scope_mode": "all_repos",
                    "expires_at": "2020-01-01T00:00:00Z",
                },
                headers=headers,
            ).status_code
            == 400
        )

        # Settings validation
        assert client.put("/v1/admin/settings", json={"presigned_ttl_seconds": 5}, headers=headers).status_code == 400
        assert (
            client.put("/v1/admin/settings", json={"public_api_url": "ftp://invalid"}, headers=headers).status_code
            == 400
        )
        assert (
            client.put(
                "/v1/admin/settings", json={"public_api_url": "https://user:pass@host"}, headers=headers
            ).status_code
            == 400
        )
        assert client.put("/v1/admin/settings", json={"public_api_url": None}, headers=headers).status_code == 200

        # Bulk empty list -> 400
        assert client.post("/v1/admin/repos/bulk", json={"repos": []}, headers=headers).status_code == 400

        # Malformed JSON / non-object JSON / empty body -> 400
        assert (
            client.post(
                "/v1/admin/repos",
                content=b"not-json",
                headers={**headers, "Content-Type": "application/json"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/repos",
                content=b"[]",
                headers={**headers, "Content-Type": "application/json"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/repos",
                content=b"",
                headers={**headers, "Content-Type": "application/json"},
            ).status_code
            == 400
        )

        # Invalid repo creation fields (non-str forge/slug, missing bare_git clone_url, invalid types)
        for bad_create in (
            {"forge": 123, "slug": "acme/x"},
            {"forge": "github", "slug": 123},
            {"forge": "bare_git", "slug": "acme/bare"},
            {"forge": "github", "slug": "acme/x", "clone_url": 123},
            {"forge": "github", "slug": "acme/x", "enabled": "yes"},
            {"forge": "github", "slug": "acme/x", "history_depth": True},
            {"forge": "github", "slug": "acme/x", "max_snapshots": 999},
            {"forge": "github", "slug": "acme/x", "poll_interval_seconds": -5},
        ):
            assert client.post("/v1/admin/repos", json=bad_create, headers=headers).status_code == 400

        # Bulk invalid shapes: >max_bulk_repos, non-bool trigger_rebuild, non-object entry
        assert (
            client.post(
                "/v1/admin/repos/bulk",
                json={"repos": [{"forge": "github", "slug": "acme/a"}], "trigger_rebuild": "yes"},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/repos/bulk",
                json={"repos": ["not-an-object"]},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/repos/bulk",
                json={"repos": [{"forge": "github", "slug": f"acme/r-{i}"} for i in range(501)]},
                headers=headers,
            ).status_code
            == 400
        )

        # Create a bare_git repo and test PATCH validation branches + clearing nullable fields
        bare_resp = client.post(
            "/v1/admin/repos",
            json={
                "forge": "bare_git",
                "slug": "acme/bare-ok",
                "clone_url": "https://git.example.com/acme/bare-ok.git",
                "token_env": "GIT_TOKEN",
                "history_depth": 100,
                "max_snapshots": 5,
                "poll_interval_seconds": 60,
            },
            headers=headers,
        )
        assert bare_resp.status_code == 201
        bare_id = bare_resp.json()["id"]

        # Cannot change forge or clear bare_git clone_url or pass invalid types
        for bad_patch in (
            {"forge": 123},
            {"forge": "github"},
            {"clone_url": None},
            {"clone_url": 123},
            {"enabled": "no"},
            {"index_enabled": "no"},
            {"history_depth": 0},
            {"max_snapshots": 101},
            {"poll_interval_seconds": -1},
        ):
            assert client.patch(f"/v1/admin/repos/{bare_id}", json=bad_patch, headers=headers).status_code == 400

        # Valid PATCH clearing optional overrides & updating clone_url / token_env / webhook_secret_env
        ok_patch = client.patch(
            f"/v1/admin/repos/{bare_id}",
            json={
                "forge": "bare_git",
                "clone_url": "https://git.example.com/acme/bare-v2.git",
                "token_env": None,
                "webhook_secret_env": "CUSTOM_HOOK_SECRET",
                "enabled": False,
                "index_enabled": False,
                "history_depth": None,
                "max_snapshots": None,
                "poll_interval_seconds": None,
            },
            headers=headers,
        )
        assert ok_patch.status_code == 200
        patched_data = ok_patch.json()
        assert patched_data["clone_url"] == "https://git.example.com/acme/bare-v2.git"
        assert patched_data["token_env"] is None
        assert patched_data["webhook_secret_env"] == "CUSTOM_HOOK_SECRET"
        assert patched_data["enabled"] is False
        assert patched_data["history_depth"] is None
        assert patched_data["max_snapshots"] is None
        assert patched_data["poll_interval_seconds"] is None

        # Filter GET /v1/admin/repos?enabled=false
        disabled_list = client.get("/v1/admin/repos?enabled=false", headers=headers)
        assert disabled_list.status_code == 200
        assert disabled_list.json()["total"] == 1

        # Rebuild validation branches (bad sha, bad branch, bad priority)
        for bad_rebuild in (
            {"sha": 123},
            {"sha": "not-hex"},
            {"branch": 123},
            {"branch": "-bad-branch"},
            {"priority": -1},
            {"priority": True},
        ):
            assert (
                client.post(f"/v1/admin/repos/{bare_id}/rebuild", json=bad_rebuild, headers=headers).status_code == 400
            )

        # Valid rebuild + cancel validation + double cancel 409
        rb = client.post(f"/v1/admin/repos/{bare_id}/rebuild", json={"branch": "main"}, headers=headers)
        assert rb.status_code == 202
        jid = rb.json()["job"]["id"]
        assert client.post(f"/v1/admin/jobs/{jid}/cancel", json={"reason": 123}, headers=headers).status_code == 400
        assert client.post(f"/v1/admin/jobs/{jid}/cancel", json={}, headers=headers).status_code == 200
        assert client.post(f"/v1/admin/jobs/{jid}/cancel", json={}, headers=headers).status_code == 409

        # Token creation validation branches
        for bad_tok in (
            {"name": ""},
            {"name": "ok", "role": "owner"},
            {"name": "ok", "role": "read", "scope_mode": "invalid"},
            {"name": "ok", "role": "read", "scope_mode": "selected_repos", "repo_ids": "bad"},
            {"name": "ok", "role": "read", "scope_mode": "selected_repos", "repo_ids": [True]},
            {"name": "ok", "role": "read", "scope_mode": "selected_repos", "repo_ids": [99999]},
            {"name": "ok", "role": "read", "scope_mode": "all_repos", "rate_limit_rpm": 0},
            {"name": "ok", "role": "read", "scope_mode": "all_repos", "expires_at": 123},
            {"name": "ok", "role": "read", "scope_mode": "all_repos", "expires_at": "not-a-date"},
        ):
            assert client.post("/v1/admin/tokens", json=bad_tok, headers=headers).status_code == 400

        # Settings validation branches (public_api_url spaces/query/non-str, bad ints, bad bools)
        for bad_settings in (
            {"public_api_url": 123},
            {"public_api_url": "https://example.com/path with spaces"},
            {"public_api_url": "https://example.com/?a=1"},
            {"enable_embeddings": "yes"},
            {"default_history_depth": 0},
            {"default_max_snapshots": 0},
            {"default_poll_interval_seconds": -1},
            {"default_rate_limit_rpm": 0},
            {"presigned_redirect_enabled": "yes"},
        ):
            assert client.put("/v1/admin/settings", json=bad_settings, headers=headers).status_code == 400

        # Invalid path IDs -> 400
        assert client.get("/v1/admin/repos/abc", headers=headers).status_code == 400
        assert client.patch("/v1/admin/repos/abc", json={}, headers=headers).status_code == 400
        assert client.delete("/v1/admin/repos/abc", headers=headers).status_code == 400
        assert client.post("/v1/admin/repos/abc/rebuild", json={}, headers=headers).status_code == 400
        assert client.get("/v1/admin/jobs/abc", headers=headers).status_code == 400
        assert client.post("/v1/admin/jobs/abc/retry", headers=headers).status_code == 400
        assert client.post("/v1/admin/jobs/abc/cancel", headers=headers).status_code == 400
        assert client.delete("/v1/admin/tokens/abc", headers=headers).status_code == 400
        assert client.get("/v1/admin/audit?limit=9999", headers=headers).status_code == 400


def test_admin_overview_with_s3_and_unhealthy_backends(tmp_path: Path) -> None:
    """Verify /v1/admin/overview reports S3 metadata and catches DB/storage health exceptions cleanly."""
    from factory_core.storage import S3Config, S3SnapshotStore

    class _ErrorStore(InMemoryApiIndexRepository):
        async def check_health(self) -> bool:
            raise RuntimeError("pg blip")

    class _ErrorS3Store(S3SnapshotStore):
        async def check_health(self, *, timeout_seconds: float | None = None) -> bool:
            raise RuntimeError("rustfs unreachable")

    store = _ErrorStore()
    s3_store = _ErrorS3Store(
        S3Config(
            endpoint_url="http://rustfs:9000",
            bucket="eidos-snapshots",
            access_key_id="k",
            secret_access_key="s",
        )
    )
    app = build_api_index_app(store=store, snapshot_store=s3_store, bootstrap_admin_token="admin-tok")
    with TestClient(app) as client:
        ov = client.get("/v1/admin/overview", headers={"Authorization": "Bearer admin-tok"})
        assert ov.status_code == 200
        data = ov.json()
        assert data["database"]["healthy"] is False
        assert "pg blip" in data["database"]["error"]
        assert data["storage"]["backend"] == "s3"
        assert data["storage"]["bucket"] == "eidos-snapshots"
        assert data["storage"]["healthy"] is False
        assert "rustfs unreachable" in data["storage"]["error"]
        # /readyz also handles exceptions cleanly -> 503
        rz = client.get("/readyz")
        assert rz.status_code == 503
        assert rz.json()["db_ok"] is False
        assert rz.json()["storage_ok"] is False


def test_admin_overview_and_repos_avoid_n_plus_one_queries(tmp_path: Path) -> None:
    """GET /v1/admin/overview and /v1/admin/repos use batched store helpers with zero N+1 per-repo snapshot loops."""
    import hashlib

    from factory_core.db.types import SnapshotCreate
    from factory_core.storage import snapshot_object_key

    class _CountingAdminStore(InMemoryApiIndexRepository):
        def __init__(self) -> None:
            super().__init__()
            self.single_latest_calls = 0
            self.list_snapshots_calls = 0
            self.count_indexed_calls = 0
            self.batch_latest_calls = 0
            self.batch_counts_calls = 0

        async def get_latest_snapshot(
            self,
            repo_id: int,
            *,
            branch: str | None = None,
            schema_version: str | None = None,
        ):  # type: ignore[override]
            self.single_latest_calls += 1
            return await super().get_latest_snapshot(repo_id, branch=branch, schema_version=schema_version)

        async def list_snapshots(
            self,
            repo_id: int,
            *,
            branch: str | None = None,
            has_portal: bool | None = None,
            limit: int = 50,
        ):  # type: ignore[override]
            self.list_snapshots_calls += 1
            return await super().list_snapshots(repo_id, branch=branch, has_portal=has_portal, limit=limit)

        async def count_indexed_repos(self) -> int:
            self.count_indexed_calls += 1
            return await super().count_indexed_repos()

        async def get_branch_latest_snapshots_for_repos(self, repo_ids):  # type: ignore[override]
            self.batch_latest_calls += 1
            return await super().get_branch_latest_snapshots_for_repos(repo_ids)

        async def count_snapshots_for_repos(self, repo_ids):  # type: ignore[override]
            self.batch_counts_calls += 1
            return await super().count_snapshots_for_repos(repo_ids)

    store = _CountingAdminStore()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    fs_store.root_dir.mkdir(parents=True, exist_ok=True)

    async def _seed() -> None:
        digest = hashlib.sha256(b"payload").hexdigest()
        for i in range(15):
            repo = await store.create_repo(forge="github", slug=f"acme/svc-{i:02d}", default_branch="main")
            if i < 10:
                for rev in range(2):
                    sha = f"{i:02x}{rev:038x}"
                    await store.commit_snapshot(
                        SnapshotCreate(
                            repo_id=repo.id,
                            commit_sha=sha,
                            branch="main",
                            schema_version="4",
                            embedding_schema_version="",
                            uncompressed_sha256=digest,
                            uncompressed_bytes=7,
                            zstd_object_key=snapshot_object_key(
                                repo_id=repo.id,
                                commit_sha=sha,
                                schema_version="4",
                                embedding_schema_version="",
                                uncompressed_sha256=digest,
                                encoding="zstd",
                            ),
                            zstd_sha256=digest,
                            zstd_bytes=7,
                            gzip_object_key=snapshot_object_key(
                                repo_id=repo.id,
                                commit_sha=sha,
                                schema_version="4",
                                embedding_schema_version="",
                                uncompressed_sha256=digest,
                                encoding="gzip",
                            ),
                            gzip_sha256=digest,
                            gzip_bytes=7,
                        ),
                        update_latest=True,
                    )

    asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="admin-tok")
    headers = {"Authorization": "Bearer admin-tok"}
    with TestClient(app) as client:
        ov = client.get("/v1/admin/overview", headers=headers)
        assert ov.status_code == 200
        assert ov.json()["repos_total"] == 15
        assert ov.json()["repos_indexed"] == 10
        assert ov.json()["snapshots_total"] == 20

        repos_resp = client.get("/v1/admin/repos?limit=10&offset=0", headers=headers)
        assert repos_resp.status_code == 200
        repos_data = repos_resp.json()
        assert repos_data["total"] == 15
        assert len(repos_data["items"]) == 10
        assert all(item["snapshot_count"] == 2 for item in repos_data["items"])
        assert all(item["latest_snapshot"] is not None for item in repos_data["items"])

        empty_page = client.get("/v1/admin/repos?limit=10&offset=50", headers=headers)
        assert empty_page.status_code == 200
        assert empty_page.json()["items"] == []

    assert store.single_latest_calls == 0
    assert store.list_snapshots_calls == 0
    assert store.count_indexed_calls == 1
    assert store.batch_latest_calls == 1
    assert store.batch_counts_calls == 1


def test_admin_tracked_branches_crud_exact_rebuild_and_distinct_count(tmp_path: Path) -> None:
    """Admin CRUD persists tracked_branches, validates globs, enqueues exact branches on create, and counts distinct repos."""
    import hashlib

    from factory_core.db.types import SnapshotCreate

    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    app = build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="admin-tok")
    headers = {"Authorization": "Bearer admin-tok", "X-Eidos-Actor": "ops-bob"}

    with TestClient(app) as client:
        # Reject invalid branch patterns with 400
        for bad_patterns in (["release/***"], ["../evil"], ["a" * 256], [f"b/{i}" for i in range(51)]):
            bad_resp = client.post(
                "/v1/admin/repos",
                json={"forge": "github", "slug": "acme/bad-br", "tracked_branches": bad_patterns},
                headers=headers,
            )
            assert bad_resp.status_code == 400

        # Create repo with exact branches + glob: trigger_rebuild enqueues exact branches only (not glob)
        created = client.post(
            "/v1/admin/repos",
            json={
                "forge": "github",
                "slug": "acme/multi",
                "default_branch": "main",
                "tracked_branches": ["main", "release/2.x", "release/*"],
                "trigger_rebuild": True,
            },
            headers=headers,
        )
        assert created.status_code == 201
        repo_data = created.json()
        repo_id = repo_data["id"]
        assert repo_data["tracked_branches"] == ["main", "release/2.x", "release/*"]
        jobs = asyncio.run(store.list_jobs(repo_id=repo_id))
        assert sorted(j.branch for j in jobs) == ["main", "release/2.x"]

        # Seed latest snapshots on BOTH main and release/2.x -> repos_indexed must still be 1!
        digest = hashlib.sha256(b"x").hexdigest()
        for br, sha in (("main", "1" * 40), ("release/2.x", "2" * 40)):
            asyncio.run(
                store.commit_snapshot(
                    SnapshotCreate(
                        repo_id=repo_id,
                        commit_sha=sha,
                        branch=br,
                        schema_version="4",
                        embedding_schema_version="",
                        uncompressed_sha256=digest,
                        uncompressed_bytes=1,
                        zstd_object_key=f"k/{br}.zst",
                        zstd_sha256=digest,
                        zstd_bytes=1,
                        gzip_object_key=f"k/{br}.gz",
                        gzip_sha256=digest,
                        gzip_bytes=1,
                    ),
                    update_latest=True,
                )
            )
        ov = client.get("/v1/admin/overview", headers=headers)
        assert ov.status_code == 200
        assert ov.json()["repos_indexed"] == 1
        assert ov.json()["snapshots_total"] == 2

        detail = client.get(f"/v1/admin/repos/{repo_id}", headers=headers)
        assert detail.status_code == 200
        assert [s["branch"] for s in detail.json()["branch_snapshots"]] == ["main", "release/2.x"]

        # PATCH with empty tracked_branches resets to [default_branch]
        patched = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={"tracked_branches": []},
            headers=headers,
        )
        assert patched.status_code == 200
        assert patched.json()["tracked_branches"] == ["main"]

        # PATCH default_branch when tracked_branches equals [old_default] keeps default tracking in sync
        renamed = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={"default_branch": "trunk"},
            headers=headers,
        )
        assert renamed.status_code == 200
        assert renamed.json()["tracked_branches"] == ["trunk"]

        # PATCH with invalid tracked_branches returns 400 (never 500)
        for bad_patch_branches in (["release/***"], ["café"], ["a/.hidden"], ["a.lock/b"], ["bad]name"]):
            bad_patch = client.patch(
                f"/v1/admin/repos/{repo_id}",
                json={"tracked_branches": bad_patch_branches},
                headers=headers,
            )
            assert bad_patch.status_code == 400

        # PATCH tracked_branches with custom patterns, then bulk_upsert omitting tracked_branches preserves them!
        custom_patch = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={"tracked_branches": ["trunk", "release/*"]},
            headers=headers,
        )
        assert custom_patch.status_code == 200
        bulk_preserve = client.post(
            "/v1/admin/repos/bulk",
            json={
                "repos": [
                    {"forge": "github", "slug": "acme/multi", "default_branch": "trunk"},
                ],
                "trigger_rebuild": False,
            },
            headers=headers,
        )
        assert bulk_preserve.status_code == 200
        assert bulk_preserve.json()["items"][0]["tracked_branches"] == ["trunk", "release/*"]

        # Bulk upsert with explicit tracked_branches: [] resets to [default_branch]
        bulk_reset = client.post(
            "/v1/admin/repos/bulk",
            json={
                "repos": [
                    {
                        "forge": "github",
                        "slug": "acme/multi",
                        "default_branch": "trunk",
                        "tracked_branches": [],
                    },
                ],
                "trigger_rebuild": False,
            },
            headers=headers,
        )
        assert bulk_reset.status_code == 200
        assert bulk_reset.json()["items"][0]["tracked_branches"] == ["trunk"]

        # Bulk upsert updating default_branch on single-default repo auto-syncs tracked_branches when omitted
        bulk_autosync = client.post(
            "/v1/admin/repos/bulk",
            json={
                "repos": [
                    {"forge": "github", "slug": "acme/multi", "default_branch": "main"},
                ],
                "trigger_rebuild": False,
            },
            headers=headers,
        )
        assert bulk_autosync.status_code == 200
        assert bulk_autosync.json()["items"][0]["tracked_branches"] == ["main"]

        # Glob-only tracked_branches matching default_branch (e.g. ["**"]) enqueues default_branch on trigger_rebuild=True
        glob_all = client.post(
            "/v1/admin/repos",
            json={
                "forge": "github",
                "slug": "acme/glob-all",
                "default_branch": "main",
                "tracked_branches": ["**"],
                "trigger_rebuild": True,
            },
            headers=headers,
        )
        assert glob_all.status_code == 201
        glob_all_data = glob_all.json()
        assert glob_all_data["active_job"] is not None
        assert glob_all_data["active_job"]["branch"] == "main"
        assert [j["branch"] for j in glob_all_data["active_jobs"]] == ["main"]

        # Glob-only tracked_branches NOT matching default_branch (e.g. ["release/*"]) enqueues zero initial jobs
        glob_rel = client.post(
            "/v1/admin/repos",
            json={
                "forge": "github",
                "slug": "acme/glob-rel",
                "default_branch": "main",
                "tracked_branches": ["release/*"],
                "trigger_rebuild": True,
            },
            headers=headers,
        )
        assert glob_rel.status_code == 201
        assert glob_rel.json()["active_job"] is None
        assert glob_rel.json()["active_jobs"] == []

        # Concurrent multi-branch queued jobs are ALL surfaced in active_jobs on GET /v1/admin/repos & /v1/admin/repos/{id}
        r1 = client.post(f"/v1/admin/repos/{repo_id}/rebuild", json={"branch": "main"}, headers=headers)
        r2 = client.post(f"/v1/admin/repos/{repo_id}/rebuild", json={"branch": "release/2.x"}, headers=headers)
        assert r1.status_code == 202 and r2.status_code == 202

        detail_active = client.get(f"/v1/admin/repos/{repo_id}", headers=headers)
        assert detail_active.status_code == 200
        active_branches = sorted(j["branch"] for j in detail_active.json()["active_jobs"])
        assert active_branches == ["main", "release/2.x"]
        assert detail_active.json()["active_job"] is not None

        list_active = client.get("/v1/admin/repos?q=acme/multi", headers=headers)
        assert list_active.status_code == 200
        listed_multi = next(item for item in list_active.json()["items"] if item["id"] == repo_id)
        assert sorted(j["branch"] for j in listed_multi["active_jobs"]) == ["main", "release/2.x"]


def test_admin_github_app_repo_validation_switching_and_client_isolation(tmp_path: Path) -> None:
    """Verify GitHub App repo create/bulk/patch/switch validation, raw PEM rejection, path traversal blocking, and client omission."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        bootstrap_admin_token="admin-tok",
        allowed_secret_envs=frozenset({"GITHUB_TOKEN", "GH_APP_PRIVATE_KEY"}),
        allowed_secret_file_dirs=("/var/run/secrets/eidos-factory/github-app",),
    )
    admin_headers = {"Authorization": "Bearer admin-tok"}
    dashes = "-" * 5
    raw_pem = f"{dashes}BEGIN RSA PRIVATE KEY{dashes}\nMIIBFAKE\n{dashes}END RSA PRIVATE KEY{dashes}"

    with TestClient(app) as client:
        # Mint a read token to verify GET /v1/repos omits GitHub App metadata
        tok_resp = client.post(
            "/v1/admin/tokens",
            json={"name": "reader", "role": "read", "scope_mode": "all_repos"},
            headers=admin_headers,
        )
        assert tok_resp.status_code == 201
        read_headers = {"Authorization": f"Bearer {tok_resp.json()['plaintext_token']}"}

        # Invalid GitHub App payloads rejected with 400
        invalid_payloads = [
            # Raw PEM inside credential reference fields
            {"forge": "github", "slug": "acme/pem-tok", "token_env": raw_pem},
            {
                "forge": "github",
                "slug": "acme/pem-env",
                "github_app_id": 10,
                "github_app_installation_id": 20,
                "github_app_private_key_env": raw_pem,
            },
            {
                "forge": "github",
                "slug": "acme/pem-file",
                "github_app_id": 10,
                "github_app_installation_id": 20,
                "github_app_private_key_file": raw_pem,
            },
            # Path traversal and disallowed mount root
            {
                "forge": "github",
                "slug": "acme/trav",
                "github_app_id": 10,
                "github_app_installation_id": 20,
                "github_app_private_key_file": "/var/run/secrets/eidos-factory/github-app/../../etc/passwd",
            },
            {
                "forge": "github",
                "slug": "acme/bad-dir",
                "github_app_id": 10,
                "github_app_installation_id": 20,
                "github_app_private_key_file": "/etc/secret.pem",
            },
            # Non-github forge
            {
                "forge": "gitlab",
                "slug": "acme/gl-app",
                "github_app_id": 10,
                "github_app_installation_id": 20,
                "github_app_private_key_env": "GH_APP_PRIVATE_KEY",
            },
            # Dual PAT + GitHub App
            {
                "forge": "github",
                "slug": "acme/dual",
                "token_env": "GITHUB_TOKEN",
                "github_app_id": 10,
                "github_app_installation_id": 20,
                "github_app_private_key_env": "GH_APP_PRIVATE_KEY",
            },
            # Both env + file or missing key ref
            {
                "forge": "github",
                "slug": "acme/both",
                "github_app_id": 10,
                "github_app_installation_id": 20,
                "github_app_private_key_env": "GH_APP_PRIVATE_KEY",
                "github_app_private_key_file": "/var/run/secrets/eidos-factory/github-app/private-key.pem",
            },
            {"forge": "github", "slug": "acme/no-key", "github_app_id": 10, "github_app_installation_id": 20},
            # Disallowed env var not in ALLOWED_SECRET_ENVS
            {
                "forge": "github",
                "slug": "acme/unlisted-key",
                "github_app_id": 10,
                "github_app_installation_id": 20,
                "github_app_private_key_env": "OTHER_KEY_ENV",
            },
            # Invalid non-positive / boolean / >INT64_MAX app_id & installation_id
            {
                "forge": "github",
                "slug": "acme/zero-id",
                "github_app_id": 0,
                "github_app_installation_id": 20,
                "github_app_private_key_env": "GH_APP_PRIVATE_KEY",
            },
            {
                "forge": "github",
                "slug": "acme/overflow-app-id",
                "github_app_id": 9_223_372_036_854_775_808,
                "github_app_installation_id": 20,
                "github_app_private_key_env": "GH_APP_PRIVATE_KEY",
            },
            {
                "forge": "github",
                "slug": "acme/overflow-inst-id",
                "github_app_id": 10,
                "github_app_installation_id": 9_223_372_036_854_775_808,
                "github_app_private_key_env": "GH_APP_PRIVATE_KEY",
            },
        ]
        for bad in invalid_payloads:
            resp = client.post("/v1/admin/repos", json=bad, headers=admin_headers)
            assert resp.status_code == 400, f"Expected 400 for {bad}, got {resp.status_code}: {resp.text}"

        # Valid GitHub App create with mounted secret file
        create_resp = client.post(
            "/v1/admin/repos",
            json={
                "forge": "github",
                "slug": "acme/app-repo",
                "github_app_id": 101,
                "github_app_installation_id": 202,
                "github_app_private_key_file": "/var/run/secrets/eidos-factory/github-app/private-key.pem",
            },
            headers=admin_headers,
        )
        assert create_resp.status_code == 201
        created = create_resp.json()
        repo_id = created["id"]
        assert created["github_app_id"] == 101
        assert created["github_app_installation_id"] == 202
        assert created["github_app_private_key_file"] == "/var/run/secrets/eidos-factory/github-app/private-key.pem"
        assert created["github_app_private_key_env"] is None

        # PATCH rejecting >INT64_MAX returns 400
        overflow_patch = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={"github_app_id": 9_223_372_036_854_775_808},
            headers=admin_headers,
        )
        assert overflow_patch.status_code == 400

        # Client GET /v1/repos omits all internal GitHub App credential refs
        client_repos = client.get("/v1/repos", headers=read_headers)
        assert client_repos.status_code == 200
        item = client_repos.json()["items"][0]
        for forbidden_key in (
            "token_env",
            "webhook_secret_env",
            "github_app_id",
            "github_app_installation_id",
            "github_app_private_key_env",
            "github_app_private_key_file",
        ):
            assert forbidden_key not in item

        # PATCH adding token_env without clearing GitHub App fails with 400
        bad_patch = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={"token_env": "GITHUB_TOKEN"},
            headers=admin_headers,
        )
        assert bad_patch.status_code == 400

        # PATCH switching file -> env atomically succeeds
        switch_env = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={
                "github_app_private_key_file": None,
                "github_app_private_key_env": "GH_APP_PRIVATE_KEY",
            },
            headers=admin_headers,
        )
        assert switch_env.status_code == 200
        assert switch_env.json()["github_app_private_key_file"] is None
        assert switch_env.json()["github_app_private_key_env"] == "GH_APP_PRIVATE_KEY"

        # PATCH switching GitHub App -> PAT atomically succeeds
        switch_pat = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={
                "github_app_id": None,
                "github_app_installation_id": None,
                "github_app_private_key_env": None,
                "token_env": "GITHUB_TOKEN",
            },
            headers=admin_headers,
        )
        assert switch_pat.status_code == 200
        assert switch_pat.json()["github_app_id"] is None
        assert switch_pat.json()["token_env"] == "GITHUB_TOKEN"

        # Audit trail records auth_mode on BOTH repo.create and repo.update and never leaks raw PEMs
        audit_resp = client.get("/v1/admin/audit", headers=admin_headers)
        assert audit_resp.status_code == 200
        audit_items = audit_resp.json()["items"]
        assert any(
            ev["action"] == "repo.create" and ev["details"].get("auth_mode") == "github_app" for ev in audit_items
        )
        assert any(
            ev["action"] == "repo.update" and ev["details"].get("auth_mode") == "github_app" for ev in audit_items
        )
        assert any(ev["action"] == "repo.update" and ev["details"].get("auth_mode") == "pat" for ev in audit_items)
        assert "BEGIN RSA PRIVATE KEY" not in audit_resp.text

        # Bulk upsert supports GitHub App repos
        bulk_resp = client.post(
            "/v1/admin/repos/bulk",
            json={
                "repos": [
                    {
                        "forge": "github",
                        "slug": "acme/bulk-app",
                        "github_app_id": 101,
                        "github_app_installation_id": 202,
                        "github_app_private_key_env": "GH_APP_PRIVATE_KEY",
                    }
                ]
            },
            headers=admin_headers,
        )
        assert bulk_resp.status_code == 200
        assert bulk_resp.json()["items"][0]["github_app_id"] == 101

        # Store-level CheckViolation ValueError translates cleanly to HTTP 400 (not 409 or 500) on create/update/bulk
        orig_create = store.create_repo
        orig_update = store.update_repo
        orig_bulk = store.bulk_upsert_repos

        async def _raise_check(*_args: object, **_kwargs: object) -> Any:
            raise ValueError("Invalid repository configuration: database check constraint violated.")

        store.create_repo = _raise_check  # type: ignore[method-assign]
        store.update_repo = _raise_check  # type: ignore[method-assign]
        store.bulk_upsert_repos = _raise_check  # type: ignore[method-assign]
        try:
            chk_create = client.post(
                "/v1/admin/repos",
                json={"forge": "github", "slug": "acme/chk-create"},
                headers=admin_headers,
            )
            assert chk_create.status_code == 400
            chk_patch = client.patch(
                f"/v1/admin/repos/{repo_id}",
                json={"enabled": True},
                headers=admin_headers,
            )
            assert chk_patch.status_code == 400
            chk_bulk = client.post(
                "/v1/admin/repos/bulk",
                json={"repos": [{"forge": "github", "slug": "acme/chk-bulk"}]},
                headers=admin_headers,
            )
            assert chk_bulk.status_code == 400
        finally:
            store.create_repo = orig_create  # type: ignore[method-assign]
            store.update_repo = orig_update  # type: ignore[method-assign]
            store.bulk_upsert_repos = orig_bulk  # type: ignore[method-assign]


def test_admin_wave1_sql_pagination_overview_order_atomicity_nul_and_url_port(tmp_path: Path) -> None:
    """Cover H3 (6 SQL-paginated lists + slug batching), M3 (DB health before stats), M5 (tx rollback, concurrent 404,
    validated audit fields), L-API-1 (NUL byte rejection), and L-API-3 (public_api_url port bounds).
    """

    class _TrackingStore(InMemoryApiIndexRepository):
        def __init__(self) -> None:
            super().__init__()
            self.list_repos_calls: list[tuple[int, int]] = []
            self.count_repos_calls = 0
            self.get_repo_slugs_calls: list[list[int]] = []
            self.count_jobs_calls = 0
            self.count_tokens_calls = 0
            self.count_audit_calls = 0
            self.count_creds_calls = 0
            self.count_sources_calls = 0
            self.stats_calls = 0

        async def list_repos(self, **kwargs: Any):  # type: ignore[override]
            self.list_repos_calls.append((kwargs.get("limit", 100), kwargs.get("offset", 0)))
            return await super().list_repos(**kwargs)

        async def count_repos(self, **kwargs: Any) -> int:  # type: ignore[override]
            self.count_repos_calls += 1
            return await super().count_repos(**kwargs)

        async def get_repo_slugs_by_ids(self, repo_ids):  # type: ignore[override]
            self.get_repo_slugs_calls.append(list(repo_ids))
            return await super().get_repo_slugs_by_ids(repo_ids)

        async def count_jobs(self, **kwargs: Any) -> int:  # type: ignore[override]
            self.count_jobs_calls += 1
            return await super().count_jobs(**kwargs)

        async def count_api_tokens(self, **kwargs: Any) -> int:  # type: ignore[override]
            self.count_tokens_calls += 1
            return await super().count_api_tokens(**kwargs)

        async def count_audit_events(self, **kwargs: Any) -> int:  # type: ignore[override]
            self.count_audit_calls += 1
            return await super().count_audit_events(**kwargs)

        async def count_forge_credentials(self, **kwargs: Any) -> int:  # type: ignore[override]
            self.count_creds_calls += 1
            return await super().count_forge_credentials(**kwargs)

        async def count_discovery_sources(self, **kwargs: Any) -> int:  # type: ignore[override]
            self.count_sources_calls += 1
            return await super().count_discovery_sources(**kwargs)

        async def get_queue_stats(self):  # type: ignore[override]
            self.stats_calls += 1
            return await super().get_queue_stats()

    store = _TrackingStore()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    fs_store.root_dir.mkdir(parents=True, exist_ok=True)
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        bootstrap_admin_token="admin-tok",
        allowed_secret_envs=frozenset({"GITHUB_TOKEN", "GITLAB_TOKEN"}),
    )
    headers = {"Authorization": "Bearer admin-tok", "X-Eidos-Actor": "ops-wave1"}

    with TestClient(app) as client:
        # Seed data across all 6 admin tables
        created_ids: list[int] = []
        for idx in range(5):
            r = client.post(
                "/v1/admin/repos",
                json={
                    "forge": "github" if idx % 2 == 0 else "gitlab",
                    "slug": f"acme/page-{idx}",
                    "trigger_rebuild": True,
                },
                headers=headers,
            )
            assert r.status_code == 201
            created_ids.append(r.json()["id"])

        for idx in range(3):
            assert (
                client.post(
                    "/v1/admin/tokens",
                    json={"name": f"tok-{idx}", "role": "read", "scope_mode": "all_repos"},
                    headers=headers,
                ).status_code
                == 201
            )
            assert (
                client.post(
                    "/v1/admin/credentials",
                    json={
                        "name": f"cred-{idx}",
                        "forge": "github",
                        "auth_kind": "pat",
                        "token_env": "GITHUB_TOKEN",
                    },
                    headers=headers,
                ).status_code
                == 201
            )
            assert (
                client.post(
                    "/v1/admin/discovery-sources",
                    json={"forge": "github", "org_or_group": f"org-{idx}"},
                    headers=headers,
                ).status_code
                == 201
            )

        # H3: All 6 admin list endpoints push exact limit/offset + COUNT(*) and jobs uses get_repo_slugs_by_ids (NOT list_repos!)
        store.list_repos_calls.clear()
        store.get_repo_slugs_calls.clear()

        r_page = client.get("/v1/admin/repos?forge=github&limit=2&offset=1", headers=headers)
        assert r_page.status_code == 200
        assert r_page.json()["total"] == 3
        assert len(r_page.json()["items"]) == 2
        assert store.list_repos_calls == [(2, 1)]
        assert store.count_repos_calls >= 1

        store.list_repos_calls.clear()
        j_page = client.get("/v1/admin/jobs?limit=2&offset=1", headers=headers)
        assert j_page.status_code == 200
        assert j_page.json()["total"] == 5
        assert len(j_page.json()["items"]) == 2
        assert all(item["repo_slug"] is not None for item in j_page.json()["items"])
        assert store.list_repos_calls == []
        assert len(store.get_repo_slugs_calls) == 1
        assert len(store.get_repo_slugs_calls[0]) <= 2
        assert store.count_jobs_calls >= 1

        t_page = client.get("/v1/admin/tokens?limit=2&offset=1", headers=headers)
        assert t_page.status_code == 200 and t_page.json()["total"] == 3 and len(t_page.json()["items"]) == 2
        assert store.count_tokens_calls >= 1

        a_page = client.get("/v1/admin/audit?actor=ops-wave1&limit=3&offset=1", headers=headers)
        assert a_page.status_code == 200 and a_page.json()["total"] >= 10 and len(a_page.json()["items"]) == 3
        assert store.count_audit_calls >= 1

        c_page = client.get("/v1/admin/credentials?limit=2&offset=1", headers=headers)
        assert c_page.status_code == 200 and c_page.json()["total"] == 3 and len(c_page.json()["items"]) == 2
        assert store.count_creds_calls >= 1

        d_page = client.get("/v1/admin/discovery-sources?limit=2&offset=1", headers=headers)
        assert d_page.status_code == 200 and d_page.json()["total"] == 3 and len(d_page.json()["items"]) == 2
        assert store.count_sources_calls >= 1

        # M3: /v1/admin/overview probes DB health BEFORE calling stats queries
        store.stats_calls = 0
        store.set_healthy(False)
        ov_down = client.get("/v1/admin/overview", headers=headers)
        assert ov_down.status_code == 200
        assert ov_down.json()["database"]["healthy"] is False
        assert store.stats_calls == 0
        store.set_healthy(True)

        # M5: audit_events.details.fields records ONLY validated schema field names (never untrusted payload keys)
        patch_untrusted = client.patch(
            f"/v1/admin/repos/{created_ids[0]}",
            json={"enabled": False, "untrusted_key": "evil", "__proto__": "bad"},
            headers=headers,
        )
        assert patch_untrusted.status_code == 200
        settings_untrusted = client.put(
            "/v1/admin/settings",
            json={"default_history_depth": 600, "evil_field": "drop-me"},
            headers=headers,
        )
        assert settings_untrusted.status_code == 200
        recent_audits = client.get("/v1/admin/audit?limit=5", headers=headers).json()["items"]
        repo_upd_ev = next(ev for ev in recent_audits if ev["action"] == "repo.update")
        assert repo_upd_ev["details"]["fields"] == ["enabled"]
        settings_upd_ev = next(ev for ev in recent_audits if ev["action"] == "settings.update")
        assert settings_upd_ev["details"]["fields"] == ["default_history_depth"]

        # M5: atomic rollback when enqueue_job fails during create_repo / bulk_upsert_repos + concurrent delete KeyError -> 404
        orig_enqueue = store.enqueue_job

        async def _fail_enqueue(*_a: Any, **_kw: Any) -> Any:
            raise KeyError("concurrently deleted")

        store.enqueue_job = _fail_enqueue  # type: ignore[method-assign]
        try:
            audit_count_before = asyncio.run(store.count_audit_events())
            r_fail = client.post(
                "/v1/admin/repos",
                json={"forge": "github", "slug": "acme/rollback-single", "trigger_rebuild": True},
                headers=headers,
            )
            assert r_fail.status_code == 404
            assert asyncio.run(store.get_repo_by_forge_slug("github", "acme/rollback-single")) is None
            assert asyncio.run(store.count_audit_events()) == audit_count_before

            b_fail = client.post(
                "/v1/admin/repos/bulk",
                json={"repos": [{"forge": "github", "slug": "acme/rollback-bulk"}], "trigger_rebuild": True},
                headers=headers,
            )
            assert b_fail.status_code == 404
            assert asyncio.run(store.get_repo_by_forge_slug("github", "acme/rollback-bulk")) is None
            assert asyncio.run(store.count_audit_events()) == audit_count_before

            rb_fail = client.post(
                f"/v1/admin/repos/{created_ids[0]}/rebuild",
                json={"branch": "main"},
                headers=headers,
            )
            assert rb_fail.status_code == 404
            assert asyncio.run(store.count_audit_events()) == audit_count_before
        finally:
            store.enqueue_job = orig_enqueue  # type: ignore[method-assign]

        # L-API-1: NUL bytes (\x00) rejected with 400 across admin query & body text fields
        assert client.get("/v1/admin/repos?q=acme%00evil", headers=headers).status_code == 400
        assert client.get("/v1/admin/audit?actor=ops%00evil", headers=headers).status_code == 400
        assert client.get("/v1/admin/audit?action=repo%00create", headers=headers).status_code == 400
        assert client.get("/v1/admin/audit?target_type=repo%00x", headers=headers).status_code == 400
        assert (
            client.post(
                "/v1/admin/tokens",
                json={"name": "bad\x00token", "role": "read", "scope_mode": "all_repos"},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/tokens",
                json={"name": "bad\ntoken", "role": "read", "scope_mode": "all_repos"},
                headers=headers,
            ).status_code
            == 400
        )
        job_id = j_page.json()["items"][0]["id"]
        assert (
            client.post(
                f"/v1/admin/jobs/{job_id}/cancel",
                json={"reason": "cancel\x00now"},
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/repos",
                json={"forge": "github", "slug": "acme/nul-br", "default_branch": "main\x00bad"},
                headers=headers,
            ).status_code
            == 400
        )

        # L-API-3: public_api_url rejects out-of-range or malformed ports cleanly with 400
        for bad_url in (
            "https://api.example.com:0",
            "https://api.example.com:65536",
            "https://api.example.com:notaport",
        ):
            assert (
                client.put("/v1/admin/settings", json={"public_api_url": bad_url}, headers=headers).status_code == 400
            )
        assert (
            client.put(
                "/v1/admin/settings",
                json={"public_api_url": "https://api.example.com:8443"},
                headers=headers,
            ).status_code
            == 200
        )
