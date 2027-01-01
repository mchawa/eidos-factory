"""Tests binding INV-API-PORTAL-SECURITY-ISOLATION: auth, traversal guards, MIME allowlist, caching, tickets, and CSP sandbox."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import orjson
import pytest
from fastapi.testclient import TestClient

from api_index import (
    PortalTicketError,
    PortalTicketLogFilter,
    PortalTicketSigner,
    build_api_index_app,
    install_portal_access_log_filter,
    load_api_index_settings_from_env,
)
from api_index.services.auth import generate_api_token
from api_index.services.portal import build_portal_csp, redact_portal_ticket_in_text
from factory_core.db.types import SnapshotCreate
from factory_core.observability import JsonLogFormatter
from factory_core.storage import (
    FilesystemSnapshotStore,
    StorageError,
    StoredObjectMeta,
    is_immutable_portal_asset,
    portal_object_key,
    portal_object_prefix,
    snapshot_object_key,
    validate_portal_asset_path,
)

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_tests_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


async def _seed_portal_repo(
    store: InMemoryApiIndexRepository,
    snap_store: FilesystemSnapshotStore,
) -> tuple[int, int, str, str, str]:
    await store.update_server_settings(portal_enabled=False)
    repo_a = await store.create_repo(forge="github", slug="acme/alpha", portal_enabled=True)
    repo_b = await store.create_repo(forge="github", slug="acme/beta", portal_enabled=False)
    sha_a = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    sha_b = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    prefix_a = portal_object_prefix(repo_id=repo_a.id, commit_sha=sha_a)
    prefix_b = portal_object_prefix(repo_id=repo_b.id, commit_sha=sha_b)

    await snap_store.put_object_bytes(
        portal_object_key(repo_id=repo_a.id, commit_sha=sha_a, relative_path="index.html"),
        b"<!doctype html><html><body>Alpha Portal</body></html>",
        content_type="text/html; charset=utf-8",
    )
    await snap_store.put_object_bytes(
        portal_object_key(repo_id=repo_a.id, commit_sha=sha_a, relative_path="assets/portal-a09faa7e733a.js"),
        b"console.log('alpha');",
        content_type="text/javascript; charset=utf-8",
    )
    await snap_store.put_object_bytes(
        portal_object_key(repo_id=repo_a.id, commit_sha=sha_a, relative_path="assets/portal-f1417114220e.css"),
        b"body{color:#fff}",
        content_type="text/css; charset=utf-8",
    )
    await snap_store.put_object_bytes(
        portal_object_key(repo_id=repo_a.id, commit_sha=sha_a, relative_path="specs/SYS-ALPHA.json"),
        b'{"id":"SYS-ALPHA"}',
        content_type="application/json; charset=utf-8",
    )
    await snap_store.put_object_bytes(
        portal_object_key(repo_id=repo_a.id, commit_sha=sha_a, relative_path="favicon.svg"),
        b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
        content_type="image/svg+xml",
    )
    await snap_store.put_object_bytes(
        f"{prefix_a}/evil.xhtml",
        b"<html xmlns='http://www.w3.org/1999/xhtml'><script>alert(1)</script></html>",
        content_type="application/xhtml+xml",
    )
    await snap_store.put_object_bytes(
        portal_object_key(repo_id=repo_b.id, commit_sha=sha_b, relative_path="index.html"),
        b"<!doctype html><html><body>Beta Portal</body></html>",
        content_type="text/html; charset=utf-8",
    )

    digest = hashlib.sha256(b"sqlite").hexdigest()
    now = datetime.now(UTC)
    for repo_id, sha, pfx in ((repo_a.id, sha_a, prefix_a), (repo_b.id, sha_b, prefix_b)):
        await store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo_id,
                commit_sha=sha,
                branch="main",
                schema_version="2.0",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                uncompressed_bytes=6,
                zstd_object_key=snapshot_object_key(
                    repo_id=repo_id,
                    commit_sha=sha,
                    schema_version="2.0",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    encoding="zstd",
                ),
                zstd_sha256=digest,
                zstd_bytes=6,
                gzip_object_key=snapshot_object_key(
                    repo_id=repo_id,
                    commit_sha=sha,
                    schema_version="2.0",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    encoding="gzip",
                ),
                gzip_sha256=digest,
                gzip_bytes=6,
                portal_prefix=pfx,
                portal_built_at=now,
            )
        )

    read_a, read_a_prefix, read_a_hash = generate_api_token("read")
    await store.create_api_token(
        name="reader-alpha",
        token_prefix=read_a_prefix,
        token_hash=read_a_hash,
        role="read",
        scope_mode="selected_repos",
        repo_ids=[repo_a.id],
    )
    return repo_a.id, repo_b.id, sha_a, sha_b, read_a


@pytest.mark.invariant
def test_portal_auth_traversal_headers_tickets_and_isolation(tmp_path: Path) -> None:
    """INV-API-PORTAL-SECURITY-ISOLATION: verify scoped auth, traversal rejection, MIME allowlist, cache headers, ticket revocation, and CSP sandbox."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    repo_a_id, repo_b_id, sha_a, _sha_b, read_a = asyncio.run(_seed_portal_repo(store, fs_store))

    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        bootstrap_admin_token="admin-secret-token",
        portal_signing_secret="portal-hmac-secret-test-key",
        portal_ticket_ttl_seconds=300,
    )
    auth_a = {"Authorization": f"Bearer {read_a}"}
    auth_admin = {"Authorization": "Bearer admin-secret-token"}

    with TestClient(app, base_url="http://testserver") as client:
        # 1. Auth & repo scope enforced before lookup (401/403)
        assert client.get(f"/v1/repos/{repo_a_id}/portal").status_code == 401
        assert client.get(f"/v1/repos/{repo_a_id}/portal/").status_code == 401
        assert client.post(f"/v1/repos/{repo_a_id}/portal/ticket").status_code == 401
        assert client.get(f"/v1/repos/{repo_b_id}/portal/", headers=auth_a).status_code == 403
        assert client.get(f"/v1/repos/{repo_b_id}/portal", headers=auth_a).status_code == 403
        assert client.post(f"/v1/repos/{repo_b_id}/portal/ticket", headers=auth_a).status_code == 403

        # 2. Trailing slash redirect works for authorized caller and rejects disabled portal with 404
        redir = client.get(f"/v1/repos/{repo_a_id}/portal", headers=auth_a, follow_redirects=False)
        assert redir.status_code == 302
        assert redir.headers["location"] == f"/v1/repos/{repo_a_id}/portal/"
        assert (
            client.get(f"/v1/repos/{repo_b_id}/portal", headers=auth_admin, follow_redirects=False).status_code == 404
        )

        # 3. HTML response enforces strict CSP sandbox allow-scripts WITHOUT allow-same-origin/forms/top-nav/popups
        html_resp = client.get(f"/v1/repos/{repo_a_id}/portal/", headers=auth_a)
        assert html_resp.status_code == 200
        assert "Alpha Portal" in html_resp.text
        assert html_resp.headers["content-type"].startswith("text/html")
        assert html_resp.headers["x-content-type-options"] == "nosniff"
        assert html_resp.headers["referrer-policy"] == "no-referrer"
        assert html_resp.headers["x-frame-options"] == "DENY"
        assert html_resp.headers["cache-control"] == "private, no-store"
        assert html_resp.headers["pragma"] == "no-cache"
        assert html_resp.headers["cross-origin-resource-policy"] == "cross-origin"
        assert html_resp.headers["access-control-allow-origin"] == "*"
        assert "access-control-allow-credentials" not in html_resp.headers
        csp = html_resp.headers["content-security-policy"]
        assert "sandbox allow-scripts;" in csp
        assert "allow-same-origin" not in csp
        assert "allow-forms" not in csp
        assert "allow-top-navigation" not in csp
        assert "allow-popups" not in csp
        assert "http://testserver" in csp
        assert "object-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp

        # 4. Content-hashed asset gets private immutable Cache-Control; non-hashed JSON gets no-store
        js_resp = client.get(f"/v1/repos/{repo_a_id}/portal/assets/portal-a09faa7e733a.js", headers=auth_a)
        assert js_resp.status_code == 200
        assert js_resp.headers["content-type"].startswith("text/javascript")
        assert js_resp.headers["cache-control"] == "private, max-age=31536000, immutable"
        assert "content-security-policy" not in js_resp.headers

        spec_resp = client.get(f"/v1/repos/{repo_a_id}/portal/specs/SYS-ALPHA.json", headers=auth_a)
        assert spec_resp.status_code == 200
        assert spec_resp.headers["content-type"].startswith("application/json")
        assert spec_resp.headers["cache-control"] == "private, no-store"

        svg_resp = client.get(f"/v1/repos/{repo_a_id}/portal/favicon.svg", headers=auth_a)
        assert svg_resp.status_code == 200
        assert svg_resp.headers["content-type"].startswith("image/svg+xml")
        assert svg_resp.headers["x-content-type-options"] == "nosniff"
        assert svg_resp.headers["x-frame-options"] == "DENY"
        assert svg_resp.headers["cache-control"] == "private, no-store"
        svg_csp = svg_resp.headers["content-security-policy"]
        assert (
            svg_csp == "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'"
        )
        assert "allow-scripts" not in svg_csp
        assert "allow-same-origin" not in svg_csp

        # 5. Disallowed extension (.xhtml) rejected 404
        assert client.get(f"/v1/repos/{repo_a_id}/portal/evil.xhtml", headers=auth_a).status_code == 404

        # 6. Per-repo portal_enabled=False overrides global False -> 404 even for admin
        assert client.get(f"/v1/repos/{repo_b_id}/portal/", headers=auth_admin).status_code == 404
        assert client.post(f"/v1/repos/{repo_b_id}/portal/ticket", headers=auth_admin).status_code == 404

        # 7. Path-traversal guards (encoded .., double-encoded, backslash, null byte, hidden file, double slash)
        for bad_path in (
            f"/v1/repos/{repo_a_id}/portal/%2e%2e/index-snapshot",
            f"/v1/repos/{repo_a_id}/portal/%252e%252e/index-snapshot",
            f"/v1/repos/{repo_a_id}/portal/assets%5csecret.js",
            f"/v1/repos/{repo_a_id}/portal/index.html%00.js",
            f"/v1/repos/{repo_a_id}/portal/.env",
            f"/v1/repos/{repo_a_id}/portal/assets//portal-a09faa7e733a.js",
        ):
            bad_resp = client.get(bad_path, headers=auth_a)
            assert bad_resp.status_code == 400, f"Expected 400 for {bad_path}, got {bad_resp.status_code}"

        # 8. Ticket minting & cookie-free capability serving
        ticket_resp = client.post(f"/v1/repos/{repo_a_id}/portal/ticket", json={}, headers=auth_a)
        assert ticket_resp.status_code == 200
        assert ticket_resp.headers["cache-control"] == "no-store"
        ticket_data = ticket_resp.json()
        ticket = ticket_data["ticket"]
        assert read_a not in ticket
        assert "admin-secret-token" not in ticket
        assert ticket_data["commit_sha"] == sha_a
        assert ticket_data["portal_path"] == f"/v1/portal/{ticket}/"

        t_redir = client.get(f"/v1/portal/{ticket}", follow_redirects=False)
        assert t_redir.status_code == 302
        assert t_redir.headers["location"] == f"/v1/portal/{ticket}/"

        t_html = client.get(f"/v1/portal/{ticket}/")
        assert t_html.status_code == 200
        assert "Alpha Portal" in t_html.text
        assert "sandbox allow-scripts;" in t_html.headers["content-security-policy"]
        assert "allow-same-origin" not in t_html.headers["content-security-policy"]

        t_js = client.get(f"/v1/portal/{ticket}/assets/portal-a09faa7e733a.js")
        assert t_js.status_code == 200
        assert t_js.headers["cache-control"] == "private, max-age=31536000, immutable"

        # Tampered ticket rejected 401; traversal via ticket route rejected 400
        assert client.get(f"/v1/portal/{ticket[:-2]}aa/").status_code == 401
        assert client.get("/v1/portal/not-a-valid-ticket/").status_code == 401
        assert client.get(f"/v1/portal/{ticket}/%2e%2e/secret").status_code == 400

        # 9. Disabling portal_enabled on repo IMMEDIATELY revokes existing ticket and direct route (incl. root redirect)
        patch_resp = client.patch(
            f"/v1/admin/repos/{repo_a_id}",
            json={"portal_enabled": False},
            headers=auth_admin,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["portal_enabled"] is False
        assert client.get(f"/v1/portal/{ticket}/").status_code == 404
        assert client.get(f"/v1/repos/{repo_a_id}/portal", headers=auth_a, follow_redirects=False).status_code == 404
        assert client.get(f"/v1/repos/{repo_a_id}/portal/", headers=auth_a).status_code == 404

        # Clearing override back to null inherits global settings.portal_enabled=True
        clear_resp = client.patch(
            f"/v1/admin/repos/{repo_a_id}",
            json={"portal_enabled": None},
            headers=auth_admin,
        )
        assert clear_resp.status_code == 200
        assert clear_resp.json()["portal_enabled"] is None
        assert client.get(f"/v1/portal/{ticket}/").status_code == 404
        settings_resp = client.put("/v1/admin/settings", json={"portal_enabled": True}, headers=auth_admin)
        assert settings_resp.status_code == 200
        assert settings_resp.json()["portal_enabled"] is True
        assert client.get(f"/v1/portal/{ticket}/").status_code == 200


def test_portal_helpers_signer_expiry_and_csp_injection_guard() -> None:
    """Verify validate_portal_asset_path, immutable detection, signer expiry, and CSP origin sanitization."""
    assert validate_portal_asset_path("index.html") == "index.html"
    assert validate_portal_asset_path("assets/portal-a09faa7e733a.js") == "assets/portal-a09faa7e733a.js"
    for bad in ("", "../a", "a/../../b", "a\\b", "a\x00b", "%2e%2e", "/abs", "dir/", "a//b", ".secret", "a b.js"):
        with pytest.raises(StorageError):
            validate_portal_asset_path(bad)

    assert is_immutable_portal_asset("assets/portal-a09faa7e733a.js") is True
    assert is_immutable_portal_asset("assets/portal-data-7159d7e7f87f.js") is True
    assert is_immutable_portal_asset("assets/portal-f1417114220e.css") is True
    assert is_immutable_portal_asset("index.html") is False
    assert is_immutable_portal_asset("specs/SYS-A.json") is False
    assert is_immutable_portal_asset("favicon.svg") is False

    signer = PortalTicketSigner(signing_secret="s1", default_ttl_seconds=120)
    token, _ = signer.sign(repo_id=7, commit_sha="deadbeef", now_unix=1_000)
    verified = signer.verify(token, now_unix=1_050)
    assert verified.repo_id == 7
    assert verified.portal_prefix == "portals/repo-7/deadbeef"
    with pytest.raises(PortalTicketError):
        signer.verify(token, now_unix=1_200)
    other_signer = PortalTicketSigner(signing_secret="s2", default_ttl_seconds=120)
    with pytest.raises(PortalTicketError):
        other_signer.verify(token, now_unix=1_050)

    # Host-header injection attempts fall back cleanly to origin-less CSP
    evil_csp = build_portal_csp("https://evil.example; script-src *")
    assert "evil.example" not in evil_csp
    assert "sandbox allow-scripts;" in evil_csp
    assert "connect-src 'none'" in evil_csp


def test_portal_secret_env_guard_and_ticket_ttl_env_bounds(tmp_path: Path) -> None:
    """Reject PORTAL_SIGNING_SECRET and PORTAL_* via repo admin endpoints and verify PORTAL_TICKET_TTL_SECONDS bounds."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    repo_a_id, _repo_b_id, _sha_a, _sha_b, _read_a = asyncio.run(_seed_portal_repo(store, fs_store))

    # Even if an operator misconfigures ALLOWED_SECRET_ENVS to include PORTAL_SIGNING_SECRET, hard denylist wins!
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        bootstrap_admin_token="admin-secret-token",
        allowed_secret_envs=frozenset({"GITHUB_TOKEN", "PORTAL_SIGNING_SECRET", "PORTAL_CUSTOM"}),
    )
    auth_admin = {"Authorization": "Bearer admin-secret-token"}

    with TestClient(app, base_url="http://testserver") as client:
        for field in ("token_env", "webhook_secret_env"):
            for bad_env in ("PORTAL_SIGNING_SECRET", "PORTAL_TICKET_TTL_SECONDS", "PORTAL_CUSTOM"):
                res_post = client.post(
                    "/v1/admin/repos",
                    json={"forge": "github", "slug": "acme/evil-ref", field: bad_env},
                    headers=auth_admin,
                )
                assert res_post.status_code == 400, (field, bad_env, res_post.text)
                assert "forbidden" in res_post.json()["error"].lower()

                res_patch = client.patch(
                    f"/v1/admin/repos/{repo_a_id}",
                    json={field: bad_env},
                    headers=auth_admin,
                )
                assert res_patch.status_code == 400, (field, bad_env, res_patch.text)
                assert "forbidden" in res_patch.json()["error"].lower()

    # PORTAL_TICKET_TTL_SECONDS env parsing & bounds [60, 86400] with safe fallback to 3600
    base_env = {"DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/db"}
    assert load_api_index_settings_from_env(base_env).portal_ticket_ttl_seconds == 3600
    assert (
        load_api_index_settings_from_env({**base_env, "PORTAL_TICKET_TTL_SECONDS": "60"}).portal_ticket_ttl_seconds
        == 60
    )
    assert (
        load_api_index_settings_from_env({**base_env, "PORTAL_TICKET_TTL_SECONDS": "86400"}).portal_ticket_ttl_seconds
        == 86_400
    )
    assert (
        load_api_index_settings_from_env({**base_env, "PORTAL_TICKET_TTL_SECONDS": "900"}).portal_ticket_ttl_seconds
        == 900
    )
    for out_of_bounds in ("59", "0", "-10", "86401", "not-an-int", ""):
        assert (
            load_api_index_settings_from_env(
                {**base_env, "PORTAL_TICKET_TTL_SECONDS": out_of_bounds}
            ).portal_ticket_ttl_seconds
            == 3600
        )


def test_portal_access_log_filter_redacts_tickets(tmp_path: Path) -> None:
    """Verify uvicorn.access filter scrubs plaintext signed portal tickets while preserving trailing asset paths."""
    signer = PortalTicketSigner(signing_secret="log-filter-secret", default_ttl_seconds=300)
    ticket, _ = signer.sign(repo_id=42, commit_sha="1234567890abcdef1234567890abcdef12345678")

    # build_api_index_app attaches PortalTicketLogFilter to uvicorn.access idempotently
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="admin-tok")
    install_portal_access_log_filter()

    access_logger = logging.getLogger("uvicorn.access")
    portal_filters = [f for f in access_logger.filters if isinstance(f, PortalTicketLogFilter)]
    assert len(portal_filters) == 1

    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(JsonLogFormatter("api-index"))
    access_logger.addHandler(handler)
    prev_level = access_logger.level
    prev_propagate = access_logger.propagate
    access_logger.setLevel(logging.INFO)
    access_logger.propagate = False
    try:
        # 1. Exact uvicorn tuple-arg format for root, index, and nested asset with query string
        access_logger.info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:51234", "GET", f"/v1/portal/{ticket}", "1.1", 302)
        access_logger.info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:51234", "GET", f"/v1/portal/{ticket}/", "1.1", 200)
        access_logger.info(
            '%s - "%s %s HTTP/%s" %d',
            "10.0.0.1:51234",
            "GET",
            f"/v1/portal/{ticket}/assets/portal-a09faa7e733a.js?v=1",
            "1.1",
            200,
        )
        # 2. Direct pre-formatted message and dict-style logging args
        access_logger.info(f"direct GET /v1/portal/{ticket}/specs/SYS.json")
        access_logger.info("mapped %(path)s", {"path": f"/v1/portal/{ticket}/favicon.svg"})
    finally:
        access_logger.removeHandler(handler)
        access_logger.setLevel(prev_level)
        access_logger.propagate = prev_propagate

    output = buf.getvalue()
    assert ticket not in output
    lines = [orjson.loads(line) for line in output.strip().splitlines()]
    assert len(lines) == 5
    assert 'GET /v1/portal/[REDACTED] HTTP/1.1" 302' in lines[0]["message"]
    assert 'GET /v1/portal/[REDACTED]/ HTTP/1.1" 200' in lines[1]["message"]
    assert 'GET /v1/portal/[REDACTED]/assets/portal-a09faa7e733a.js?v=1 HTTP/1.1" 200' in lines[2]["message"]
    assert lines[3]["message"] == "direct GET /v1/portal/[REDACTED]/specs/SYS.json"
    assert lines[4]["message"] == "mapped /v1/portal/[REDACTED]/favicon.svg"
    assert redact_portal_ticket_in_text("/v1/repos/1/index-snapshot") == "/v1/repos/1/index-snapshot"


def test_portal_head_short_circuit_explicit_sha_and_tls_proxy_csp(tmp_path: Path) -> None:
    """Verify HEAD uses head_object without streaming, explicit ticket sha works/validates, and TLS proxy/public_api_url CSP origins match HTTPS."""

    class _SpyStore(FilesystemSnapshotStore):
        def __init__(self, root_dir: Path) -> None:
            super().__init__(root_dir)
            self.head_calls: list[str] = []
            self.stream_calls: list[str] = []
            self.fail_head = False

        async def head_object(self, key: str) -> StoredObjectMeta | None:
            self.head_calls.append(key)
            if self.fail_head:
                raise StorageError("head outage")
            meta = await super().head_object(key)
            if meta is None:
                return None
            return StoredObjectMeta(
                key=meta.key,
                size_bytes=meta.size_bytes,
                last_modified=meta.last_modified,
                etag='"s3-head-etag-abc123"',
            )

        def get_object_stream(self, key: str, *, chunk_size: int = 65536) -> AsyncIterator[bytes]:
            self.stream_calls.append(key)
            return super().get_object_stream(key, chunk_size=chunk_size)

    store = InMemoryApiIndexRepository()
    spy_store = _SpyStore(tmp_path / "snaps")
    repo_a_id, _repo_b_id, sha_a, _sha_b, read_a = asyncio.run(_seed_portal_repo(store, spy_store))

    # Commit an older snapshot for repo_a with a distinct portal bundle to test explicit sha selection
    sha_older = "1111111111111111111111111111111111111111"
    older_prefix = portal_object_prefix(repo_id=repo_a_id, commit_sha=sha_older)
    digest = hashlib.sha256(b"older").hexdigest()

    async def _seed_older() -> None:
        await spy_store.put_object_bytes(
            portal_object_key(repo_id=repo_a_id, commit_sha=sha_older, relative_path="index.html"),
            b"<!doctype html><html><body>Older Alpha Portal</body></html>",
            content_type="text/html; charset=utf-8",
        )
        await store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo_a_id,
                commit_sha=sha_older,
                branch="main",
                schema_version="2.0",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                uncompressed_bytes=5,
                zstd_object_key=snapshot_object_key(
                    repo_id=repo_a_id,
                    commit_sha=sha_older,
                    schema_version="2.0",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    encoding="zstd",
                ),
                zstd_sha256=digest,
                zstd_bytes=5,
                gzip_object_key=snapshot_object_key(
                    repo_id=repo_a_id,
                    commit_sha=sha_older,
                    schema_version="2.0",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    encoding="gzip",
                ),
                gzip_sha256=digest,
                gzip_bytes=5,
                portal_prefix=older_prefix,
                portal_built_at=datetime.now(UTC),
            ),
            update_latest=False,
        )

    asyncio.run(_seed_older())

    app = build_api_index_app(
        store=store,
        snapshot_store=spy_store,
        bootstrap_admin_token="admin-secret-token",
        portal_signing_secret="portal-hmac-secret-test-key",
        portal_ticket_ttl_seconds=300,
    )
    auth_a = {"Authorization": f"Bearer {read_a}"}
    auth_admin = {"Authorization": "Bearer admin-secret-token"}

    with TestClient(app, base_url="http://api-index:8081") as client:
        # 1. Explicit sha on PortalTicketRequest (valid older sha, blank sha, missing sha, invalid sha)
        older_ticket_resp = client.post(
            f"/v1/repos/{repo_a_id}/portal/ticket",
            json={"sha": sha_older.upper()},
            headers=auth_a,
        )
        assert older_ticket_resp.status_code == 200
        older_ticket = older_ticket_resp.json()["ticket"]
        assert older_ticket_resp.json()["commit_sha"] == sha_older
        older_html = client.get(f"/v1/portal/{older_ticket}/")
        assert older_html.status_code == 200
        assert "Older Alpha Portal" in older_html.text

        blank_sha_resp = client.post(f"/v1/repos/{repo_a_id}/portal/ticket", json={"sha": "   "}, headers=auth_a)
        assert blank_sha_resp.status_code == 200
        assert blank_sha_resp.json()["commit_sha"] == sha_a

        missing_sha_resp = client.post(
            f"/v1/repos/{repo_a_id}/portal/ticket",
            json={"sha": "9999999999999999999999999999999999999999"},
            headers=auth_a,
        )
        assert missing_sha_resp.status_code == 404

        for invalid_sha in ("abc", "not-a-hex-sha", "123456g"):
            bad_sha_resp = client.post(
                f"/v1/repos/{repo_a_id}/portal/ticket",
                json={"sha": invalid_sha},
                headers=auth_a,
            )
            assert bad_sha_resp.status_code == 400

        # 2. HEAD short-circuit uses head_object and NEVER calls get_object_stream
        spy_store.head_calls.clear()
        spy_store.stream_calls.clear()
        head_direct = client.head(f"/v1/repos/{repo_a_id}/portal/assets/portal-a09faa7e733a.js", headers=auth_a)
        assert head_direct.status_code == 200
        assert head_direct.content == b""
        assert head_direct.headers["content-type"].startswith("text/javascript")
        assert head_direct.headers["cache-control"] == "private, max-age=31536000, immutable"
        assert int(head_direct.headers["content-length"]) == len(b"console.log('alpha');")
        assert "etag" in head_direct.headers

        head_ticket = client.head(f"/v1/portal/{older_ticket}/")
        assert head_ticket.status_code == 200
        assert head_ticket.content == b""
        assert "sandbox allow-scripts;" in head_ticket.headers["content-security-policy"]
        assert int(head_ticket.headers["content-length"]) == len(
            b"<!doctype html><html><body>Older Alpha Portal</body></html>"
        )

        head_missing = client.head(f"/v1/repos/{repo_a_id}/portal/assets/missing.js", headers=auth_a)
        assert head_missing.status_code == 404

        spy_store.fail_head = True
        head_503 = client.head(f"/v1/portal/{older_ticket}/")
        spy_store.fail_head = False
        assert head_503.status_code == 503

        assert len(spy_store.head_calls) == 4
        assert spy_store.stream_calls == []

        # 3. TLS reverse-proxy CSP origin derivation: X-Forwarded-Proto/Host when public_api_url unset
        proxy_html = client.get(
            f"/v1/repos/{repo_a_id}/portal/",
            headers={
                **auth_a,
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "api.acme.example:443",
            },
        )
        assert proxy_html.status_code == 200
        proxy_csp = proxy_html.headers["content-security-policy"]
        assert "script-src 'unsafe-inline' https://api.acme.example;" in proxy_csp
        assert "style-src 'unsafe-inline' https://api.acme.example;" in proxy_csp
        assert "connect-src https://api.acme.example;" in proxy_csp
        assert "http://api-index:8081" not in proxy_csp

        # Malicious X-Forwarded-Host fails closed to origin-less CSP
        injected_html = client.get(
            f"/v1/repos/{repo_a_id}/portal/",
            headers={
                **auth_a,
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "evil.example; script-src *",
            },
        )
        assert injected_html.status_code == 200
        injected_csp = injected_html.headers["content-security-policy"]
        assert "evil.example" not in injected_csp
        assert "connect-src 'none';" in injected_csp

        # 4. server_settings.public_api_url overrides request/proxy host for CSP origin
        upd = client.put(
            "/v1/admin/settings",
            json={"public_api_url": "https://index.acme.example/api"},
            headers=auth_admin,
        )
        assert upd.status_code == 200

        pub_html = client.get(
            f"/v1/portal/{older_ticket}/",
            headers={"X-Forwarded-Host": "ignored-proxy.internal"},
        )
        assert pub_html.status_code == 200
        pub_csp = pub_html.headers["content-security-policy"]
        assert "script-src 'unsafe-inline' https://index.acme.example;" in pub_csp
        assert "style-src 'unsafe-inline' https://index.acme.example;" in pub_csp
        assert "connect-src https://index.acme.example;" in pub_csp
        assert "ignored-proxy.internal" not in pub_csp
        assert "/api" not in pub_csp
