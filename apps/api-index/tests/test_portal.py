"""Tests binding INV-API-PORTAL-SECURITY-ISOLATION: auth, traversal guards, MIME allowlist, caching, tickets, and CSP sandbox."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from api_index import (
    PortalTicketError,
    PortalTicketSigner,
    build_api_index_app,
)
from api_index.services.auth import generate_api_token
from api_index.services.portal import build_portal_csp
from factory_core.db.types import SnapshotCreate
from factory_core.storage import (
    FilesystemSnapshotStore,
    StorageError,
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

        # 2. Trailing slash redirect works for authorized caller
        redir = client.get(f"/v1/repos/{repo_a_id}/portal", headers=auth_a, follow_redirects=False)
        assert redir.status_code == 302
        assert redir.headers["location"] == f"/v1/repos/{repo_a_id}/portal/"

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

        # 9. Disabling portal_enabled on repo IMMEDIATELY revokes existing ticket and direct route
        patch_resp = client.patch(
            f"/v1/admin/repos/{repo_a_id}",
            json={"portal_enabled": False},
            headers=auth_admin,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["portal_enabled"] is False
        assert client.get(f"/v1/portal/{ticket}/").status_code == 404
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
