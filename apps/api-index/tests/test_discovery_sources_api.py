"""Tests binding INV-API-DISCOVERY-SOURCES-CRUD-AND-GUARDS: admin CRUD, secret-ref/ReDoS validation, audit, and sync."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from api_index import build_api_index_app
from api_index.services.auth import generate_api_token
from factory_core.db.types import (
    MAX_DISCOVERY_REGEX_LEN,
    compile_safe_regex,
    validate_discovery_bounds,
    validate_org_or_group,
    validate_safe_regex,
    validate_topic_filter,
)
from factory_core.storage import FilesystemSnapshotStore

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_disc_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


def _make_app(tmp_path: Path, *, allowed_secret_envs: frozenset[str] | None = None):
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        bootstrap_admin_token="bootstrap-admin-secret",
        allowed_secret_envs=allowed_secret_envs,
    )
    return app, store


@pytest.mark.invariant
def test_discovery_sources_crud_validation_audit_and_sync(tmp_path: Path) -> None:
    """INV-API-DISCOVERY-SOURCES-CRUD-AND-GUARDS: verify role guard, CRUD lifecycle, secret-env enforcement,
    ReDoS-safe regex rejection, duplicate 409, soft delete preserving repos, 202 sync trigger, and audit_events.
    """
    app, store = _make_app(
        tmp_path,
        allowed_secret_envs=frozenset({"GITHUB_TOKEN", "GITLAB_TOKEN", "GITHUB_WEBHOOK_SECRET"}),
    )
    admin_headers = {"Authorization": "Bearer bootstrap-admin-secret", "X-Eidos-Actor": "ops@acme.test"}

    with TestClient(app) as client:
        # 1. Read-only token rejected with 403; unauthenticated rejected with 401
        raw_read, prefix, digest = generate_api_token("read")
        import asyncio

        asyncio.run(store.create_api_token(name="reader", token_prefix=prefix, token_hash=digest, role="read"))
        read_headers = {"Authorization": f"Bearer {raw_read}"}

        assert client.get("/v1/admin/discovery-sources").status_code == 401
        assert client.get("/v1/admin/discovery-sources", headers=read_headers).status_code == 403
        assert client.post("/v1/admin/discovery-sources", json={}, headers=read_headers).status_code == 403

        # 2. Reject raw tokens, forbidden control-plane envs, disallowed env vars, SSRF api_base_url, invalid forge/org
        bad_payloads = [
            {"forge": "bare_git", "org_or_group": "acme"},
            {"forge": "github", "org_or_group": "acme/nested"},
            {"forge": "gitlab", "org_or_group": "acme/../evil"},
            {"forge": "github", "org_or_group": "acme", "token_env": "ghp_rawSecretToken123456"},
            {"forge": "github", "org_or_group": "acme", "token_env": "DATABASE_URL"},
            {"forge": "github", "org_or_group": "acme", "token_env": "UNAPPROVED_TOKEN"},
            {"forge": "github", "org_or_group": "acme", "webhook_secret_env": "S3_SECRET_ACCESS_KEY"},
            {"forge": "github", "org_or_group": "acme", "api_base_url": "http://169.254.169.254/latest"},
            {"forge": "github", "org_or_group": "acme", "api_base_url": "https://user:pass@github.example.com"},
            {"forge": "github", "org_or_group": "acme", "sync_interval_seconds": 10},
            {"forge": "github", "org_or_group": "acme", "include_regex": "(a+)+$"},
            {"forge": "github", "org_or_group": "acme", "exclude_regex": "([a-z]+)*$"},
            {"forge": "github", "org_or_group": "acme", "include_regex": "(a|aa)+$"},
            {"forge": "github", "org_or_group": "acme", "include_regex": "a+(?=b)"},
            {"forge": "github", "org_or_group": "acme", "include_regex": r"([a-z]+)\1"},
            {"forge": "github", "org_or_group": "acme", "include_regex": "[unclosed"},
            {"forge": "github", "org_or_group": "acme", "include_regex": "a" * (MAX_DISCOVERY_REGEX_LEN + 1)},
            {"forge": "github", "org_or_group": "acme", "topic_filter": ["BAD TOPIC!"]},
        ]
        for payload in bad_payloads:
            resp = client.post("/v1/admin/discovery-sources", json=payload, headers=admin_headers)
            assert resp.status_code == 400, (payload, resp.status_code, resp.text)

        # 3. Create GitHub org & nested GitLab group sources cleanly
        gh_resp = client.post(
            "/v1/admin/discovery-sources",
            json={
                "forge": "github",
                "org_or_group": "Acme-Eng",
                "token_env": "GITHUB_TOKEN",
                "webhook_secret_env": "GITHUB_WEBHOOK_SECRET",
                "require_eidos_dir": True,
                "topic_filter": ["Eidos", "eidos", "backend"],
                "include_regex": "^acme-eng/(api|web)-",
                "exclude_regex": "-deprecated$",
                "auto_provision_webhook": True,
                "sync_interval_seconds": 1800,
            },
            headers=admin_headers,
        )
        assert gh_resp.status_code == 201, gh_resp.text
        gh_src = gh_resp.json()
        assert gh_src["org_or_group"] == "acme-eng"
        assert gh_src["topic_filter"] == ["eidos", "backend"]
        assert gh_src["token_env"] == "GITHUB_TOKEN"
        gh_id = gh_src["id"]

        # Duplicate (forge, org_or_group) returns 409
        dup_resp = client.post(
            "/v1/admin/discovery-sources",
            json={"forge": "github", "org_or_group": "acme-eng"},
            headers=admin_headers,
        )
        assert dup_resp.status_code == 409

        gl_resp = client.post(
            "/v1/admin/discovery-sources",
            json={
                "forge": "gitlab",
                "org_or_group": "Acme/Platform/Core",
                "api_base_url": "https://gitlab.example.com",
                "token_env": "GITLAB_TOKEN",
                "sync_interval_seconds": 0,
            },
            headers=admin_headers,
        )
        assert gl_resp.status_code == 201, gl_resp.text
        gl_src = gl_resp.json()
        assert gl_src["org_or_group"] == "acme/platform/core"
        assert gl_src["next_sync_at"] is None

        # 4. List + filter + get single
        listed = client.get("/v1/admin/discovery-sources", headers=admin_headers)
        assert listed.status_code == 200
        assert listed.json()["total"] == 2
        gh_only = client.get("/v1/admin/discovery-sources?forge=github&enabled=true", headers=admin_headers)
        assert gh_only.status_code == 200 and gh_only.json()["total"] == 1
        assert client.get("/v1/admin/discovery-sources?forge=bare_git", headers=admin_headers).status_code == 400
        assert client.get("/v1/admin/discovery-sources?enabled=maybe", headers=admin_headers).status_code == 400
        assert client.get(f"/v1/admin/discovery-sources/{gh_id}", headers=admin_headers).status_code == 200
        assert client.get("/v1/admin/discovery-sources/999", headers=admin_headers).status_code == 404
        assert client.get("/v1/admin/discovery-sources/abc", headers=admin_headers).status_code == 400

        # 5. PATCH updates fields and allows clearing nullable fields; blocks changing forge/org
        assert (
            client.patch(
                f"/v1/admin/discovery-sources/{gh_id}", json={"forge": "gitlab"}, headers=admin_headers
            ).status_code
            == 400
        )
        assert (
            client.patch(
                f"/v1/admin/discovery-sources/{gh_id}", json={"org_or_group": "other"}, headers=admin_headers
            ).status_code
            == 400
        )
        assert (
            client.patch(
                f"/v1/admin/discovery-sources/{gh_id}", json={"include_regex": "(a+)+"}, headers=admin_headers
            ).status_code
            == 400
        )
        # Invalid api_base_url error messages must reference 'api_base_url', never 'clone_url'
        bad_api_base = client.post(
            "/v1/admin/discovery-sources",
            json={"forge": "github", "org_or_group": "acme-bad-url", "api_base_url": "file:///etc/passwd"},
            headers=admin_headers,
        )
        assert bad_api_base.status_code == 400
        assert "'api_base_url'" in bad_api_base.json()["error"]
        assert "'clone_url'" not in bad_api_base.json()["error"]

        patch_resp = client.patch(
            f"/v1/admin/discovery-sources/{gh_id}",
            json={
                "enabled": False,
                "include_regex": "",
                "exclude_regex": None,
                "token_env": "",
                "topic_filter": ["platform"],
                "ignored_unknown_key": "should-not-appear-in-audit",
            },
            headers=admin_headers,
        )
        assert patch_resp.status_code == 200, patch_resp.text
        patched = patch_resp.json()
        assert patched["enabled"] is False
        assert patched["include_regex"] is None
        assert patched["exclude_regex"] is None
        assert patched["token_env"] is None
        assert patched["topic_filter"] == ["platform"]

        # 6. POST /sync sets sync_requested_at and returns 202
        sync_resp = client.post(f"/v1/admin/discovery-sources/{gh_id}/sync", headers=admin_headers)
        assert sync_resp.status_code == 202, sync_resp.text
        sync_body = sync_resp.json()
        assert sync_body["status"] == "queued"
        assert sync_body["discovery_source"]["sync_requested_at"] is not None
        assert client.post("/v1/admin/discovery-sources/999/sync", headers=admin_headers).status_code == 404

        # 7. Link a repo + committed snapshot to gh_id, then delete: ON DELETE SET NULL must preserve BOTH repo & snapshot!
        import hashlib

        from factory_core.db.types import SnapshotCreate

        linked_repo = asyncio.run(
            store.create_repo(
                forge="github",
                slug="acme-eng/api-linked",
                discovery_source_id=gh_id,
            )
        )
        snap_digest = hashlib.sha256(b"snapshot-bytes").hexdigest()
        linked_snap = asyncio.run(
            store.commit_snapshot(
                SnapshotCreate(
                    repo_id=linked_repo.id,
                    commit_sha="a" * 40,
                    branch="main",
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=snap_digest,
                    uncompressed_bytes=14,
                    zstd_object_key=f"snapshots/repo-{linked_repo.id}/{'a' * 40}.zst",
                    zstd_sha256=snap_digest,
                    zstd_bytes=14,
                    gzip_object_key=f"snapshots/repo-{linked_repo.id}/{'a' * 40}.gz",
                    gzip_sha256=snap_digest,
                    gzip_bytes=14,
                ),
                update_latest=True,
            )
        )
        before_del = client.get(f"/v1/admin/repos/{linked_repo.id}", headers=admin_headers)
        assert before_del.status_code == 200
        assert before_del.json()["discovery_source_id"] == gh_id
        assert len(before_del.json()["snapshots"]) == 1

        del_resp = client.delete(f"/v1/admin/discovery-sources/{gh_id}", headers=admin_headers)
        assert del_resp.status_code == 200
        assert del_resp.json() == {"deleted": True, "discovery_source_id": gh_id}
        assert client.delete(f"/v1/admin/discovery-sources/{gh_id}", headers=admin_headers).status_code == 404

        after_del = client.get(f"/v1/admin/repos/{linked_repo.id}", headers=admin_headers)
        assert after_del.status_code == 200
        assert after_del.json()["discovery_source_id"] is None
        assert len(after_del.json()["snapshots"]) == 1
        assert after_del.json()["snapshots"][0]["id"] == linked_snap.id
        assert after_del.json()["snapshots"][0]["commit_sha"] == "a" * 40

        # 8. Every mutation wrote audit_events attributed to ops@acme.test
        audits = client.get("/v1/admin/audit?target_type=discovery_source", headers=admin_headers).json()["items"]
        actions = [ev["action"] for ev in audits]
        assert "discovery_source.create" in actions
        assert "discovery_source.update" in actions
        assert "discovery_source.sync_requested" in actions
        assert "discovery_source.delete" in actions
        assert all(ev["actor"] == "ops@acme.test" for ev in audits)
        upd_audit = next(ev for ev in audits if ev["action"] == "discovery_source.update")
        assert upd_audit["details"]["fields"] == [
            "enabled",
            "exclude_regex",
            "include_regex",
            "token_env",
            "topic_filter",
        ]
        assert "ignored_unknown_key" not in upd_audit["details"]["fields"]


def test_discovery_safe_regex_and_validators_edge_cases() -> None:
    """Validate safe-regex ReDoS scanner allows normal repo filters and blocks dangerous patterns."""
    assert validate_safe_regex("^acme/(api|web|core)-[a-z0-9_-]+$") is not None
    assert validate_safe_regex(r"^(?P<team>[a-z]+)/svc-[0-9]{1,3}$") is not None
    assert validate_safe_regex("[]a]-svc") is not None
    assert compile_safe_regex("  ") is None
    assert compile_safe_regex("^acme/foo") is not None

    for dangerous in (
        "(a+)+$",
        "(a*)*",
        "(?:a?)+b",
        "(a|a)+",
        "(.*a){10}",
        ".*.*",
        "a++",
        "a**",
        "(?P=foo)",
        "(?<=foo)bar",
        "(?>foo)",
        "(?(1)a|b)",
        "a" + "\n" + "b",
        "foo\\",
        "unclosed)",
        "(?P<unclosed",
        "(?Pbad)",
        "(?<bad)",
        "(?i)foo",
        "(?#unclosed",
        "a{3,1}",
        "a+b+c+d+e+f+g+",
        ".*a.*b.*c.*d",
        "a*a*a*a*b",
        "[^x]*[^y]*[^z]*b",
        "(a*a*a*a*b)",
        r"([\s\S])*([\s\S])*b",
        ".*a.*b.*c",
        "a{1,500}a{1,500}a{1,500}b",
        "a*a*a*a*a*a*b",
        "(a*)b*",
        "a{0,9}a{0,9}a{0,9}a{0,9}a{0,9}a{0,9}a{0,9}a{0,9}a{0,9}b",
        "a{0,1}a{0,1}a{0,1}a{0,1}a{0,1}a{0,1}b",
        "(?:a*|)a*b",
        "^(?:a*|)a*b",
        "a*x?a*b",
        "a*b?a*b",
        "^a*x?a*b",
        "^a*(?:x|)a*b",
        "^a*x{0,3}a*b",
        "^a|b*c*d",
        r"\Aa|b*c*d",
        r"^a*\bb*c",
        "a{65}",
        "((a|aa))+$",
        "^((?:a|aa))+$",
        "^((a|aa)){24}!$",
        "^" + "(a|aa)" * 24 + "!$",
        "^" + "(?:a|aa)" * 6 + "!$",
        "^(((a|aa))){12}!$",
        "^(a|aa){2}$",
        "^(a|aa)?$",
    ):
        with pytest.raises(ValueError):
            validate_safe_regex(dangerous)

    import time

    for safe_pat in (
        "^acme/(api|web|core)-[a-z0-9_-]+$",
        r"^(?P<team>[a-z]+)/svc-[0-9]{1,3}$",
        "^acme/.*-svc$",
        r"\Aacme/[a-z]+/[a-z]+\Z",
        "^acme/(api|web)-[a-z]+/[a-z]+$",
        "^org/[a-z0-9_-]+/[a-z0-9_-]+$",
        "^a*aa*b",
        ".*-deprecated$",
    ):
        compiled = compile_safe_regex(safe_pat)
        assert compiled is not None
        t0 = time.perf_counter()
        compiled.search("a" * 512)
        assert (time.perf_counter() - t0) < 0.01

    assert validate_org_or_group("github", "/Acme-Org/") == "acme-org"
    assert validate_org_or_group("gitlab", "/Org/Sub_Group/Team/") == "org/sub_group/team"
    with pytest.raises(ValueError):
        validate_org_or_group("github", "org/sub")
    with pytest.raises(ValueError):
        validate_org_or_group("gitlab", "org/bad.git")
    with pytest.raises(ValueError):
        validate_topic_filter("eidos")  # bare str rejected
    with pytest.raises(ValueError):
        validate_topic_filter([f"t{i}" for i in range(33)])
    validate_discovery_bounds(sync_interval_seconds=0)
    validate_discovery_bounds(sync_interval_seconds=60)
    with pytest.raises(ValueError):
        validate_discovery_bounds(sync_interval_seconds=30)
