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
    PortalTicketConfigurationError,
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
    # Self-describing slug--id portal prefixes also sign & verify cleanly, while mismatched repo IDs fail closed
    slug_prefix = portal_object_prefix(
        repo_id=7, commit_sha="deadbeef", build_id="0123456789abcdef", repo_slug="acme/billing"
    )
    assert slug_prefix == "portals/acme__billing--7/deadbeef-0123456789abcdef"
    slug_tok, _ = signer.sign(repo_id=7, commit_sha="deadbeef", portal_prefix=slug_prefix, now_unix=1_000)
    slug_verified = signer.verify(slug_tok, now_unix=1_050)
    assert slug_verified.portal_prefix == slug_prefix
    with pytest.raises(StorageError):
        signer.sign(repo_id=8, commit_sha="deadbeef", portal_prefix=slug_prefix, now_unix=1_000)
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

        # 3. Proxy headers are IGNORED by default (trust_proxy_headers=False) to prevent Host/Proto spoofing!
        untrusted_proxy_html = client.get(
            f"/v1/repos/{repo_a_id}/portal/",
            headers={
                **auth_a,
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "spoofed.acme.example:443",
            },
        )
        assert untrusted_proxy_html.status_code == 200
        untrusted_csp = untrusted_proxy_html.headers["content-security-policy"]
        assert "spoofed.acme.example" not in untrusted_csp
        assert "script-src 'unsafe-inline' http://api-index:8081;" in untrusted_csp

    # With trust_proxy_headers=True: valid X-Forwarded-Proto/Host honored, injected host fails closed, public_api_url still wins!
    app_trusted = build_api_index_app(
        store=store,
        snapshot_store=spy_store,
        bootstrap_admin_token="admin-secret-token",
        portal_signing_secret="portal-hmac-secret-test-key",
        portal_ticket_ttl_seconds=300,
        trust_proxy_headers=True,
    )
    with TestClient(app_trusted, base_url="http://api-index:8081") as client:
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

        # 4. server_settings.public_api_url ALWAYS overrides request/proxy host for CSP origin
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


@pytest.mark.invariant
def test_portal_branch_history_and_ticket_pinning_isolation(tmp_path: Path) -> None:
    """INV-API-PORTAL-BRANCH-HISTORY-PINNING: branch/SHA portals, ticket pinning isolation, and private-path-free snapshot history."""
    import base64
    from datetime import timedelta

    class _SpyStore(FilesystemSnapshotStore):
        def __init__(self, root_dir: Path) -> None:
            super().__init__(root_dir)
            self.head_calls: list[str] = []
            self.stream_calls: list[str] = []

        async def head_object(self, key: str) -> StoredObjectMeta | None:
            self.head_calls.append(key)
            return await super().head_object(key)

        def get_object_stream(self, key: str, *, chunk_size: int = 65536) -> AsyncIterator[bytes]:
            self.stream_calls.append(key)
            return super().get_object_stream(key, chunk_size=chunk_size)

    store = InMemoryApiIndexRepository()
    fs_store = _SpyStore(tmp_path / "snaps")

    async def _seed() -> tuple[int, int, int, str, str, str, str, str, str, str, str]:
        await store.update_server_settings(portal_enabled=True)
        repo = await store.create_repo(
            forge="github",
            slug="acme/multi-portal",
            default_branch="main",
            tracked_branches=["main", "release/*"],
            portal_enabled=True,
        )
        disabled_repo = await store.create_repo(
            forge="github",
            slug="acme/disabled-portal",
            default_branch="main",
            enabled=False,
        )
        portal_off_repo = await store.create_repo(
            forge="github",
            slug="acme/portal-off",
            default_branch="main",
            portal_enabled=False,
        )
        sha_main_old = "1000000000000000000000000000000000000001"
        sha_main = "2000000000000000000000000000000000000002"
        sha_rel_a = "3000000000000000000000000000000000000003"
        sha_rel_no_portal = "4000000000000000000000000000000000000004"
        sha_shared = "5000000000000000000000000000000000000005"
        sha_whitespace = "6000000000000000000000000000000000000006"
        sha_mismatch = "7000000000000000000000000000000000000007"

        bundles = [
            (sha_main_old, "main-old"),
            (sha_main, "main-latest"),
            (sha_rel_a, "rel-2x-a"),
            (sha_shared, "shared-sha"),
        ]
        for sha, label in bundles:
            await fs_store.put_object_bytes(
                portal_object_key(repo_id=repo.id, commit_sha=sha, relative_path="index.html"),
                f"<!doctype html><html><body>Portal {label}</body></html>".encode(),
                content_type="text/html; charset=utf-8",
            )
            await fs_store.put_object_bytes(
                portal_object_key(repo_id=repo.id, commit_sha=sha, relative_path="assets/app-a09faa7e733a.js"),
                f"console.log('{label}');".encode(),
                content_type="text/javascript; charset=utf-8",
            )

        base_ts = datetime(2027, 1, 1, 10, 0, tzinfo=UTC)
        digest = hashlib.sha256(b"sqlite").hexdigest()

        def _snap(
            *,
            sha: str,
            branch: str,
            built_offset_min: int,
            portal_prefix: str | None,
            portal_warning: str | None = None,
        ) -> SnapshotCreate:
            return SnapshotCreate(
                repo_id=repo.id,
                commit_sha=sha,
                branch=branch,
                schema_version="4",
                embedding_schema_version="harrier-v1",
                uncompressed_sha256=digest,
                uncompressed_bytes=12,
                zstd_object_key=snapshot_object_key(
                    repo_id=repo.id,
                    commit_sha=sha,
                    schema_version="4",
                    embedding_schema_version="harrier-v1",
                    uncompressed_sha256=digest,
                    encoding="zstd",
                ),
                zstd_sha256=digest,
                zstd_bytes=6,
                gzip_object_key=snapshot_object_key(
                    repo_id=repo.id,
                    commit_sha=sha,
                    schema_version="4",
                    embedding_schema_version="harrier-v1",
                    uncompressed_sha256=digest,
                    encoding="gzip",
                ),
                gzip_sha256=digest,
                gzip_bytes=7,
                has_embeddings=True,
                portal_prefix=portal_prefix,
                portal_built_at=(base_ts + timedelta(minutes=built_offset_min))
                if (portal_prefix and portal_prefix.strip())
                else None,
                portal_warning=portal_warning,
                built_at=base_ts + timedelta(minutes=built_offset_min),
            )

        await store.commit_snapshot(
            _snap(
                sha=sha_main_old,
                branch="main",
                built_offset_min=1,
                portal_prefix=portal_object_prefix(repo_id=repo.id, commit_sha=sha_main_old),
            ),
            update_latest=False,
        )
        await store.commit_snapshot(
            _snap(
                sha=sha_shared,
                branch="main",
                built_offset_min=2,
                portal_prefix=portal_object_prefix(repo_id=repo.id, commit_sha=sha_shared),
            ),
            update_latest=False,
        )
        await store.commit_snapshot(
            _snap(
                sha=sha_main,
                branch="main",
                built_offset_min=3,
                portal_prefix=portal_object_prefix(repo_id=repo.id, commit_sha=sha_main),
            ),
            update_latest=True,
        )
        await store.commit_snapshot(
            _snap(
                sha=sha_rel_no_portal,
                branch="release/2.x",
                built_offset_min=4,
                portal_prefix=None,
                portal_warning="portal build timed out",
            ),
            update_latest=False,
        )
        await store.commit_snapshot(
            _snap(
                sha=sha_shared,
                branch="release/2.x",
                built_offset_min=5,
                portal_prefix=portal_object_prefix(repo_id=repo.id, commit_sha=sha_shared),
            ),
            update_latest=False,
        )
        await store.commit_snapshot(
            _snap(
                sha=sha_rel_a,
                branch="release/2.x",
                built_offset_min=6,
                portal_prefix=portal_object_prefix(repo_id=repo.id, commit_sha=sha_rel_a),
            ),
            update_latest=True,
        )
        await store.commit_snapshot(
            _snap(
                sha=sha_whitespace,
                branch="release/2.x",
                built_offset_min=7,
                portal_prefix=" \t\n\r\f\v ",
                portal_warning="whitespace prefix",
            ),
            update_latest=False,
        )
        await store.commit_snapshot(
            _snap(
                sha=sha_mismatch,
                branch="release/2.x",
                built_offset_min=8,
                portal_prefix=portal_object_prefix(repo_id=repo.id, commit_sha=sha_main),
            ),
            update_latest=False,
        )

        read_tok, read_pref, read_hash = generate_api_token("read")
        await store.create_api_token(
            name="multi-reader",
            token_prefix=read_pref,
            token_hash=read_hash,
            role="read",
            scope_mode="selected_repos",
            repo_ids=[repo.id],
        )
        return (
            repo.id,
            disabled_repo.id,
            portal_off_repo.id,
            sha_main_old,
            sha_main,
            sha_rel_a,
            sha_rel_no_portal,
            sha_shared,
            sha_whitespace,
            sha_mismatch,
            read_tok,
        )

    (
        repo_id,
        disabled_id,
        portal_off_id,
        sha_main_old,
        sha_main,
        sha_rel_a,
        sha_rel_no_portal,
        sha_shared,
        sha_whitespace,
        sha_mismatch,
        read_tok,
    ) = asyncio.run(_seed())
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        bootstrap_admin_token="admin-secret-token",
        portal_signing_secret="portal-branch-pin-secret",
        portal_ticket_ttl_seconds=300,
    )
    auth = {"Authorization": f"Bearer {read_tok}"}
    admin_auth = {"Authorization": "Bearer admin-secret-token"}
    oversized_branch = "a" * 256

    with TestClient(app, base_url="http://testserver") as client:
        # 1. GET /v1/repos exposes has_portal on branch_snapshots and latest_snapshot
        repos_body = client.get("/v1/repos", headers=auth).json()
        item = repos_body["items"][0]
        assert item["latest_snapshot"]["has_portal"] is True
        assert {bs["branch"]: bs["has_portal"] for bs in item["branch_snapshots"]} == {
            "main": True,
            "release/2.x": True,
        }

        # 2. POST /v1/repos/{id}/portal/ticket with branch, sha="latest"/"LATEST", default_branch tie-break, and errors
        t_default = client.post(f"/v1/repos/{repo_id}/portal/ticket", json={}, headers=auth)
        assert t_default.status_code == 200
        assert t_default.json()["branch"] == "main"
        assert t_default.json()["commit_sha"] == sha_main
        assert t_default.json()["portal_built_at"] is not None

        t_rel_latest = client.post(
            f"/v1/repos/{repo_id}/portal/ticket",
            json={"branch": "release/2.x", "sha": "LATEST"},
            headers=auth,
        )
        assert t_rel_latest.status_code == 200
        assert t_rel_latest.json()["branch"] == "release/2.x"
        assert t_rel_latest.json()["commit_sha"] == sha_rel_a
        rel_ticket = t_rel_latest.json()["ticket"]

        # Pinned SHA shared across branches prefers repo.default_branch ('main') when branch is omitted
        t_shared_default = client.post(
            f"/v1/repos/{repo_id}/portal/ticket",
            json={"sha": sha_shared},
            headers=auth,
        )
        assert t_shared_default.status_code == 200
        assert t_shared_default.json()["branch"] == "main"

        t_shared_rel = client.post(
            f"/v1/repos/{repo_id}/portal/ticket",
            json={"branch": "release/2.x", "sha": sha_shared},
            headers=auth,
        )
        assert t_shared_rel.status_code == 200
        assert t_shared_rel.json()["branch"] == "release/2.x"

        # Missing/whitespace/mismatched portal bundle -> 404 no-store; cross-branch mismatch -> 404 no-store
        for bad_target in (
            {"branch": "release/2.x", "sha": sha_rel_no_portal},
            {"branch": "release/2.x", "sha": sha_whitespace},
            {"branch": "release/2.x", "sha": sha_mismatch},
            {"branch": "main", "sha": sha_rel_a},
        ):
            miss_resp = client.post(f"/v1/repos/{repo_id}/portal/ticket", json=bad_target, headers=auth)
            assert miss_resp.status_code == 404, bad_target
            assert miss_resp.headers["cache-control"] == "no-store"

        # Disabled repo / portal_enabled=False -> 404 no-store across ticket & direct portal routes
        for off_id in (disabled_id, portal_off_id):
            for path_fn in (
                lambda rid=off_id: client.post(f"/v1/repos/{rid}/portal/ticket", json={}, headers=admin_auth),
                lambda rid=off_id: client.get(f"/v1/repos/{rid}/portal", headers=admin_auth, follow_redirects=False),
                lambda rid=off_id: client.get(f"/v1/repos/{rid}/portal/", headers=admin_auth),
            ):
                off_resp = path_fn()
                assert off_resp.status_code == 404
                assert off_resp.headers["cache-control"] == "no-store"

        for bad_payload in (
            {"branch": "brücke"},
            {"branch": "../evil"},
            {"branch": oversized_branch},
            {"branch": "main\n"},
            {"branch": "\t"},
            {"sha": "not-hex"},
            {"sha": "latest\t"},
        ):
            bad_resp = client.post(f"/v1/repos/{repo_id}/portal/ticket", json=bad_payload, headers=auth)
            assert bad_resp.status_code == 400, bad_payload
            assert bad_resp.headers["cache-control"] == "no-store"

        # 403 error responses on portal and snapshots also carry Cache-Control: no-store
        for forbid_resp in (
            client.get(f"/v1/repos/{disabled_id}/snapshots", headers=auth),
            client.post(f"/v1/repos/{disabled_id}/portal/ticket", json={}, headers=auth),
            client.get(f"/v1/repos/{disabled_id}/portal", headers=auth, follow_redirects=False),
            client.get(f"/v1/repos/{disabled_id}/portal/", headers=auth),
        ):
            assert forbid_resp.status_code == 403
            assert forbid_resp.headers["cache-control"] == "no-store"

        # 3. Ticket pinning isolation: release/2.x@sha_rel_a ignores query overrides and cannot access main@sha_main
        pinned_html = client.get(f"/v1/portal/{rel_ticket}/?branch=main&sha={sha_main}")
        assert pinned_html.status_code == 200
        assert "Portal rel-2x-a" in pinned_html.text
        assert "Portal main-latest" not in pinned_html.text

        pinned_js = client.get(f"/v1/portal/{rel_ticket}/assets/app-a09faa7e733a.js?branch=main&sha={sha_main_old}")
        assert pinned_js.status_code == 200
        assert "rel-2x-a" in pinned_js.text

        # Forged payload swapping commit_sha/portal_prefix to main fails HMAC verification with 401
        v, payload_b64, sig_b64 = rel_ticket.split(".")
        decoded = orjson.loads(base64.urlsafe_b64decode(payload_b64 + "=" * ((4 - len(payload_b64) % 4) % 4)))
        decoded["s"] = sha_main
        decoded["p"] = portal_object_prefix(repo_id=repo_id, commit_sha=sha_main)
        forged_payload = base64.urlsafe_b64encode(orjson.dumps(decoded)).rstrip(b"=").decode("ascii")
        assert client.get(f"/v1/portal/{v}.{forged_payload}.{sig_b64}/").status_code == 401
        assert client.get(f"/v1/portal/{rel_ticket}/%2e%2e/{sha_main}/index.html").status_code == 400

        # 4. GET/HEAD /v1/repos/{id}/portal & /{asset_path} with ?branch=&sha= (incl. trailing-slash redirect)
        redir_branch = client.get(
            f"/v1/repos/{repo_id}/portal?branch=release/2.x&sha={sha_rel_a}",
            headers=auth,
            follow_redirects=False,
        )
        assert redir_branch.status_code == 302
        assert redir_branch.headers["location"] == f"/v1/repos/{repo_id}/portal/?branch=release%2F2.x&sha={sha_rel_a}"
        assert redir_branch.headers["cache-control"] == "private, no-store"
        assert redir_branch.headers["referrer-policy"] == "no-referrer"

        for bad_q in (
            "branch=brücke",
            f"branch={oversized_branch}",
            "branch=main%0A",
            "branch=%09",
            "sha=zzz",
            "sha=latest%09",
        ):
            r_root = client.get(f"/v1/repos/{repo_id}/portal?{bad_q}", headers=auth, follow_redirects=False)
            assert r_root.status_code == 400, bad_q
            assert r_root.headers["cache-control"] == "no-store"
            r_asset = client.get(f"/v1/repos/{repo_id}/portal/index.html?{bad_q}", headers=auth)
            assert r_asset.status_code == 400, bad_q
            assert r_asset.headers["cache-control"] == "no-store"

        # Case-insensitive ?sha=latest / ?sha=LATEST on direct portal route
        for latest_val in ("latest", "LATEST"):
            latest_resp = client.get(
                f"/v1/repos/{repo_id}/portal/?branch=release%2F2.x&sha={latest_val}",
                headers=auth,
            )
            assert latest_resp.status_code == 200
            assert "Portal rel-2x-a" in latest_resp.text

        # HEAD short-circuit on ?branch=&sha= uses head_object without streaming body bytes
        fs_store.head_calls.clear()
        fs_store.stream_calls.clear()
        head_branch = client.head(
            f"/v1/repos/{repo_id}/portal/assets/app-a09faa7e733a.js?branch=main&sha={sha_main_old}",
            headers=auth,
        )
        assert head_branch.status_code == 200
        assert head_branch.content == b""
        assert int(head_branch.headers["content-length"]) == len(b"console.log('main-old');")
        assert len(fs_store.head_calls) == 1
        assert fs_store.stream_calls == []

        direct_old = client.get(
            f"/v1/repos/{repo_id}/portal/assets/app-a09faa7e733a.js?branch=main&sha={sha_main_old}",
            headers=auth,
        )
        assert direct_old.status_code == 200
        assert "main-old" in direct_old.text

        for missing_q in (
            f"branch=release/2.x&sha={sha_rel_no_portal}",
            f"branch=release/2.x&sha={sha_whitespace}",
        ):
            missing_direct = client.get(f"/v1/repos/{repo_id}/portal/?{missing_q}", headers=auth)
            assert missing_direct.status_code == 404
            assert missing_direct.headers["cache-control"] == "no-store"

        # 5. GET /v1/repos/{id}/snapshots auth, filters, ordering, limit validation, whitespace parity, and zero internal key leakage
        assert client.get(f"/v1/repos/{repo_id}/snapshots").status_code == 401
        assert client.get(f"/v1/repos/{disabled_id}/snapshots", headers=auth).status_code == 403
        assert client.get("/v1/repos/99999/snapshots", headers=auth).status_code == 403
        disabled_resp = client.get(f"/v1/repos/{disabled_id}/snapshots", headers=admin_auth)
        assert disabled_resp.status_code == 404
        assert disabled_resp.headers["cache-control"] == "no-store"

        all_snaps_resp = client.get(f"/v1/repos/{repo_id}/snapshots?offset=abc", headers=auth)
        assert all_snaps_resp.status_code == 200
        assert all_snaps_resp.headers["cache-control"] == "no-store"
        all_data = all_snaps_resp.json()
        assert all_data["repo_id"] == repo_id
        assert all_data["default_branch"] == "main"
        assert all_data["limit"] == 25
        assert len(all_data["items"]) == 8
        assert [s["commit_sha"] for s in all_data["items"]] == [
            sha_mismatch,
            sha_whitespace,
            sha_rel_a,
            sha_shared,
            sha_rel_no_portal,
            sha_main,
            sha_shared,
            sha_main_old,
        ]
        for entry in all_data["items"]:
            assert "portal_prefix" not in entry
            assert "zstd_object_key" not in entry
            assert "gzip_object_key" not in entry

        rel_only = client.get(f"/v1/repos/{repo_id}/snapshots?branch=release/2.x", headers=auth).json()
        assert [s["commit_sha"] for s in rel_only["items"]] == [
            sha_mismatch,
            sha_whitespace,
            sha_rel_a,
            sha_shared,
            sha_rel_no_portal,
        ]

        with_portal = client.get(f"/v1/repos/{repo_id}/snapshots?has_portal=true", headers=auth).json()
        assert len(with_portal["items"]) == 6
        assert all(s["has_portal"] is True for s in with_portal["items"])

        without_portal = client.get(f"/v1/repos/{repo_id}/snapshots?has_portal=false", headers=auth).json()
        assert [s["commit_sha"] for s in without_portal["items"]] == [sha_whitespace, sha_rel_no_portal]
        assert without_portal["items"][0]["has_portal"] is False
        assert without_portal["items"][1]["portal_warning"] == "portal build timed out"

        limited = client.get(f"/v1/repos/{repo_id}/snapshots?limit=2", headers=auth).json()
        assert len(limited["items"]) == 2
        assert limited["limit"] == 2

        for bad_qs in (
            "limit=0",
            "limit=-1",
            "limit=abc",
            "limit=101",
            "limit=2%0A",
            "has_portal=maybe",
            "has_portal=true%0A",
            "branch=brücke",
            f"branch={oversized_branch}",
            "branch=main%09",
        ):
            bad_snap = client.get(f"/v1/repos/{repo_id}/snapshots?{bad_qs}", headers=auth)
            assert bad_snap.status_code == 400, bad_qs
            assert bad_snap.headers["cache-control"] == "no-store"

        # Repository layer clamps out-of-range limits cleanly
        assert len(asyncio.run(store.list_snapshots(repo_id, limit=500))) == 8
        assert len(asyncio.run(store.list_snapshots(repo_id, limit=0))) == 1


def test_portal_ticket_expiry_clamp_unconfigured_503_proxy_env_and_immutable_prefix(tmp_path: Path) -> None:
    """Verify M4 (exp clamped to token.expires_at), M7 (503 when signing secret unset + ADMIN_API_TOKEN fallback),
    M8 (API_INDEX_TRUST_PROXY_HEADERS env), and M10 (immutable content-addressed portal_prefix support).
    """
    from datetime import timedelta

    # M8: API_INDEX_TRUST_PROXY_HEADERS defaults False and parses true cleanly
    base_env = {"DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/db"}
    assert load_api_index_settings_from_env(base_env).trust_proxy_headers is False
    assert (
        load_api_index_settings_from_env({**base_env, "API_INDEX_TRUST_PROXY_HEADERS": "true"}).trust_proxy_headers
        is True
    )

    # M7: Unconfigured signer fails closed (never mints single-pod ephemeral tickets); ADMIN_API_TOKEN fallback stays deterministic
    unconfigured = PortalTicketSigner(signing_secret=None, fallback_secret=None)
    assert unconfigured.is_configured is False
    with pytest.raises(PortalTicketConfigurationError):
        unconfigured.sign(repo_id=1, commit_sha="a" * 40)
    with pytest.raises(PortalTicketError):
        unconfigured.verify("v1.abc.def")

    fb_signer_1 = PortalTicketSigner(
        signing_secret=None, fallback_secret="shared-admin-secret", default_ttl_seconds=600
    )
    fb_signer_2 = PortalTicketSigner(
        signing_secret=None, fallback_secret="shared-admin-secret", default_ttl_seconds=600
    )
    assert fb_signer_1.is_configured is True
    fb_ticket, _ = fb_signer_1.sign(repo_id=5, commit_sha="b" * 40, now_unix=1_000)
    assert fb_signer_2.verify(fb_ticket, now_unix=1_050).repo_id == 5

    # M4: Direct signer clamp including remaining lifetime < 60s and already-expired token
    clamped_tok, clamped_exp = fb_signer_1.sign(
        repo_id=5,
        commit_sha="b" * 40,
        ttl_seconds=3600,
        now_unix=1_000,
        max_expires_at=datetime.fromtimestamp(1_030, tz=UTC),
    )
    assert int(clamped_exp.timestamp()) == 1_030
    assert fb_signer_1.verify(clamped_tok, now_unix=1_029).expires_at == 1_030
    with pytest.raises(PortalTicketError):
        fb_signer_1.verify(clamped_tok, now_unix=1_030)
    with pytest.raises(PortalTicketError):
        fb_signer_1.sign(
            repo_id=5,
            commit_sha="b" * 40,
            now_unix=1_000,
            max_expires_at=datetime.fromtimestamp(1_000, tz=UTC),
        )

    # End-to-end M4 + M7 + M10 via HTTP routes
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    sha_imm = "d" * 40
    imm_prefix = portal_object_prefix(repo_id=1, commit_sha=sha_imm, build_id="ab12cd34")
    digest = hashlib.sha256(b"sqlite").hexdigest()

    async def _seed_imm() -> tuple[int, str, datetime]:
        repo = await store.create_repo(forge="github", slug="acme/imm-portal", portal_enabled=True)
        await fs_store.put_object_bytes(
            portal_object_key(repo_id=repo.id, commit_sha=sha_imm, relative_path="index.html", build_id="ab12cd34"),
            b"<!doctype html><html><body>Immutable Portal Build</body></html>",
            content_type="text/html; charset=utf-8",
        )
        await store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo.id,
                commit_sha=sha_imm,
                branch="main",
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                uncompressed_bytes=6,
                zstd_object_key=snapshot_object_key(
                    repo_id=repo.id,
                    commit_sha=sha_imm,
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    encoding="zstd",
                ),
                zstd_sha256=digest,
                zstd_bytes=6,
                gzip_object_key=snapshot_object_key(
                    repo_id=repo.id,
                    commit_sha=sha_imm,
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    encoding="gzip",
                ),
                gzip_sha256=digest,
                gzip_bytes=6,
                portal_prefix=imm_prefix,
                portal_built_at=datetime.now(UTC),
            ),
            update_latest=True,
        )
        token_exp = datetime.now(UTC) + timedelta(seconds=120)
        plain, pref, thash = generate_api_token("read")
        await store.create_api_token(
            name="short-lived-reader",
            token_prefix=pref,
            token_hash=thash,
            role="read",
            scope_mode="selected_repos",
            repo_ids=[repo.id],
            expires_at=token_exp,
        )
        return repo.id, plain, token_exp

    repo_id, short_token, token_exp = asyncio.run(_seed_imm())
    short_headers = {"Authorization": f"Bearer {short_token}"}

    # M7: App with NEITHER portal_signing_secret NOR bootstrap_admin_token returns 503 on ticket mint!
    app_no_secret = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        bootstrap_admin_token=None,
        portal_signing_secret=None,
        portal_ticket_ttl_seconds=3600,
    )
    with TestClient(app_no_secret) as client:
        resp_503 = client.post(f"/v1/repos/{repo_id}/portal/ticket", json={}, headers=short_headers)
        assert resp_503.status_code == 503
        assert resp_503.headers["cache-control"] == "no-store"

    # M4 + M10: App with signing secret accepts immutable portal_prefix and clamps exp strictly <= token.expires_at!
    app_signed = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        bootstrap_admin_token="shared-admin-secret",
        portal_signing_secret=None,  # exercises deterministic ADMIN_API_TOKEN fallback
        portal_ticket_ttl_seconds=3600,
    )
    with TestClient(app_signed) as client:
        mint = client.post(f"/v1/repos/{repo_id}/portal/ticket", json={}, headers=short_headers)
        assert mint.status_code == 200, mint.text
        data = mint.json()
        assert data["portal_prefix"] == imm_prefix
        minted_exp = datetime.fromisoformat(data["expires_at"])
        assert minted_exp <= token_exp
        assert minted_exp <= datetime.now(UTC) + timedelta(seconds=125)

        served = client.get(f"/v1/portal/{data['ticket']}/")
        assert served.status_code == 200
        assert "Immutable Portal Build" in served.text

        direct = client.get(f"/v1/repos/{repo_id}/portal/", headers=short_headers)
        assert direct.status_code == 200
        assert "Immutable Portal Build" in direct.text
