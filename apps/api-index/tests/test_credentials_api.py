"""Tests binding INV-API-FORGE-CREDENTIALS-ISOLATION: CRUD, exclusivity, ON DELETE RESTRICT, audit, and client isolation."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from api_index import build_api_index_app
from api_index.services.auth import generate_api_token
from factory_core.storage import FilesystemSnapshotStore

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_creds_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


def _fake_pem_marker() -> str:
    dashes = "-" * 5
    return f"{dashes}BEGIN RSA PRIVATE KEY{dashes}\nMIIBFAKE\n{dashes}END RSA PRIVATE KEY{dashes}"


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
def test_forge_credentials_crud_isolation_exclusivity_and_restrict(tmp_path: Path) -> None:
    """INV-API-FORGE-CREDENTIALS-ISOLATION: verify admin-only CRUD, zero raw secrets/PEMs, forge immutability,
    409 on duplicate name and in-use delete (ON DELETE RESTRICT), exclusivity & forge match across repos and
    discovery_sources, webhook_token_env guards, secret-free audit_events, and clean GET /v1/repos isolation.
    """
    app, store = _make_app(
        tmp_path,
        allowed_secret_envs=frozenset(
            {
                "GITHUB_TOKEN",
                "GITLAB_TOKEN",
                "GH_APP_KEY",
                "GH_WH_TOKEN",
                "GITHUB_WEBHOOK_SECRET",
            }
        ),
    )
    admin_headers = {"Authorization": "Bearer bootstrap-admin-secret", "X-Eidos-Actor": "secops@acme.test"}
    pem = _fake_pem_marker()

    with TestClient(app) as client:
        raw_read, prefix, digest = generate_api_token("read")
        asyncio.run(store.create_api_token(name="reader", token_prefix=prefix, token_hash=digest, role="read"))
        read_headers = {"Authorization": f"Bearer {raw_read}"}

        # 1. Auth guards: 401 unauthenticated, 403 read token
        assert client.get("/v1/admin/credentials").status_code == 401
        assert client.get("/v1/admin/credentials", headers=read_headers).status_code == 403
        assert client.post("/v1/admin/credentials", json={}, headers=read_headers).status_code == 403

        # 2. Invalid payloads rejected with 400 (raw PEM, denylist, allowlist, XOR, gitlab+app, SSRF, bad name)
        bad_profiles = [
            {"name": "", "forge": "github", "auth_kind": "pat", "token_env": "GITHUB_TOKEN"},
            {"name": "bad/name", "forge": "github", "auth_kind": "pat", "token_env": "GITHUB_TOKEN"},
            {"name": "pem-name", "forge": "github", "auth_kind": "pat", "token_env": pem},
            {"name": "deny-env", "forge": "github", "auth_kind": "pat", "token_env": "DATABASE_URL"},
            {"name": "unapproved", "forge": "github", "auth_kind": "pat", "token_env": "UNAPPROVED_TOKEN"},
            {
                "name": "ssrf",
                "forge": "github",
                "auth_kind": "pat",
                "token_env": "GITHUB_TOKEN",
                "api_base_url": "http://169.254.169.254",
            },
            {"name": "bare", "forge": "bare_git", "auth_kind": "pat", "token_env": "GITHUB_TOKEN"},
            {
                "name": "gl-app",
                "forge": "gitlab",
                "auth_kind": "github_app",
                "github_app_id": 1,
                "github_app_installation_id": 2,
                "github_app_private_key_env": "GH_APP_KEY",
            },
            {
                "name": "app-no-key",
                "forge": "github",
                "auth_kind": "github_app",
                "github_app_id": 1,
                "github_app_installation_id": 2,
            },
            {
                "name": "app-both-keys",
                "forge": "github",
                "auth_kind": "github_app",
                "github_app_id": 1,
                "github_app_installation_id": 2,
                "github_app_private_key_env": "GH_APP_KEY",
                "github_app_private_key_file": "/var/run/secrets/eidos-factory/github-app/key.pem",
            },
            {
                "name": "pat-with-app",
                "forge": "github",
                "auth_kind": "pat",
                "token_env": "GITHUB_TOKEN",
                "github_app_id": 1,
            },
        ]
        for payload in bad_profiles:
            resp = client.post("/v1/admin/credentials", json=payload, headers=admin_headers)
            assert resp.status_code == 400, (payload, resp.status_code, resp.text)

        # 3. Create GitHub App (env) and GitLab PAT profiles
        gh_app_resp = client.post(
            "/v1/admin/credentials",
            json={
                "name": "acme-gh-app",
                "forge": "github",
                "auth_kind": "github_app",
                "api_base_url": "https://api.github.com",
                "github_app_id": 101,
                "github_app_installation_id": 202,
                "github_app_private_key_env": "GH_APP_KEY",
            },
            headers=admin_headers,
        )
        assert gh_app_resp.status_code == 201, gh_app_resp.text
        gh_prof = gh_app_resp.json()
        gh_prof_id = gh_prof["id"]
        assert gh_prof["repos_count"] == 0 and gh_prof["discovery_sources_count"] == 0

        gl_pat_resp = client.post(
            "/v1/admin/credentials",
            json={
                "name": "acme-gl-pat",
                "forge": "gitlab",
                "auth_kind": "pat",
                "token_env": "GITLAB_TOKEN",
            },
            headers=admin_headers,
        )
        assert gl_pat_resp.status_code == 201, gl_pat_resp.text
        gl_prof_id = gl_pat_resp.json()["id"]

        # Duplicate name returns 409
        dup = client.post(
            "/v1/admin/credentials",
            json={"name": "acme-gh-app", "forge": "github", "auth_kind": "pat", "token_env": "GITHUB_TOKEN"},
            headers=admin_headers,
        )
        assert dup.status_code == 409

        # List with forge & auth_kind filters
        listed = client.get("/v1/admin/credentials?forge=github&auth_kind=github_app", headers=admin_headers)
        assert listed.status_code == 200
        assert listed.json()["total"] == 1
        assert listed.json()["items"][0]["name"] == "acme-gh-app"

        # Forge is immutable on PATCH
        immut = client.patch(
            f"/v1/admin/credentials/{gh_prof_id}",
            json={"forge": "gitlab"},
            headers=admin_headers,
        )
        assert immut.status_code == 400

        # 4. Repo create / bulk / patch: exclusivity & forge mismatch rejected (400)
        assert (
            client.post(
                "/v1/admin/repos",
                json={"forge": "github", "slug": "acme/mismatch", "credential_profile_id": gl_prof_id},
                headers=admin_headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/repos",
                json={
                    "forge": "github",
                    "slug": "acme/conflict",
                    "credential_profile_id": gh_prof_id,
                    "token_env": "GITHUB_TOKEN",
                },
                headers=admin_headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/repos",
                json={"forge": "github", "slug": "acme/missing-prof", "credential_profile_id": 9999},
                headers=admin_headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/repos/bulk",
                json={
                    "repos": [
                        {
                            "forge": "github",
                            "slug": "acme/bulk-bad",
                            "credential_profile_id": gl_prof_id,
                        }
                    ]
                },
                headers=admin_headers,
            ).status_code
            == 400
        )

        # Valid repo using credential_profile_id
        repo_resp = client.post(
            "/v1/admin/repos",
            json={"forge": "github", "slug": "acme/profile-repo", "credential_profile_id": gh_prof_id},
            headers=admin_headers,
        )
        assert repo_resp.status_code == 201, repo_resp.text
        repo_body = repo_resp.json()
        repo_id = repo_body["id"]
        assert repo_body["auth_mode"] == "profile"
        assert repo_body["credential_profile_id"] == gh_prof_id
        assert repo_body["credential_profile_name"] == "acme-gh-app"
        assert repo_body["credential_profile_auth_kind"] == "github_app"

        # GET /v1/repos (client endpoint) MUST omit credential_profile_id and all internal credential fields!
        client_repos = client.get("/v1/repos", headers=read_headers)
        assert client_repos.status_code == 200
        item = client_repos.json()["items"][0]
        for forbidden_key in (
            "credential_profile_id",
            "credential_profile_name",
            "credential_profile_auth_kind",
            "auth_mode",
            "token_env",
            "webhook_secret_env",
            "github_app_id",
            "github_app_installation_id",
            "github_app_private_key_env",
            "github_app_private_key_file",
        ):
            assert forbidden_key not in item, f"Leaked {forbidden_key} in GET /v1/repos!"

        # 5. Discovery source with credential_profile_id and least-privilege webhook_token_env
        assert (
            client.post(
                "/v1/admin/discovery-sources",
                json={
                    "forge": "github",
                    "org_or_group": "acme-bad",
                    "credential_profile_id": gh_prof_id,
                    "token_env": "GITHUB_TOKEN",
                },
                headers=admin_headers,
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/admin/discovery-sources",
                json={
                    "forge": "github",
                    "org_or_group": "acme-bad-wh",
                    "credential_profile_id": gh_prof_id,
                    "webhook_token_env": "DATABASE_URL",
                },
                headers=admin_headers,
            ).status_code
            == 400
        )
        disc_resp = client.post(
            "/v1/admin/discovery-sources",
            json={
                "forge": "github",
                "org_or_group": "acme-org",
                "credential_profile_id": gh_prof_id,
                "webhook_token_env": "GH_WH_TOKEN",
                "webhook_secret_env": "GITHUB_WEBHOOK_SECRET",
            },
            headers=admin_headers,
        )
        assert disc_resp.status_code == 201, disc_resp.text
        disc_body = disc_resp.json()
        disc_id = disc_body["id"]
        assert disc_body["auth_mode"] == "profile"
        assert disc_body["credential_profile_id"] == gh_prof_id
        assert disc_body["credential_profile_name"] == "acme-gh-app"
        assert disc_body["webhook_token_env"] == "GH_WH_TOKEN"

        # 6. Usage counts reflect 1 repo + 1 discovery source; DELETE returns 409 (ON DELETE RESTRICT)
        detail = client.get(f"/v1/admin/credentials/{gh_prof_id}", headers=admin_headers)
        assert detail.status_code == 200
        assert detail.json()["repos_count"] == 1
        assert detail.json()["discovery_sources_count"] == 1

        blocked_del = client.delete(f"/v1/admin/credentials/{gh_prof_id}", headers=admin_headers)
        assert blocked_del.status_code == 409

        # Switching repo to inline PAT clears credential_profile_id cleanly; clearing discovery source profile frees delete
        switch_repo = client.patch(
            f"/v1/admin/repos/{repo_id}",
            json={"credential_profile_id": None, "token_env": "GITHUB_TOKEN"},
            headers=admin_headers,
        )
        assert switch_repo.status_code == 200, switch_repo.text
        assert switch_repo.json()["credential_profile_id"] is None
        assert switch_repo.json()["auth_mode"] == "pat"

        clear_disc = client.patch(
            f"/v1/admin/discovery-sources/{disc_id}",
            json={"credential_profile_id": None, "webhook_token_env": None},
            headers=admin_headers,
        )
        assert clear_disc.status_code == 200, clear_disc.text
        assert clear_disc.json()["credential_profile_id"] is None
        assert clear_disc.json()["webhook_token_env"] is None
        assert clear_disc.json()["auth_mode"] == "none"

        # Update credential profile to file-backed GitHub App
        patched_prof = client.patch(
            f"/v1/admin/credentials/{gh_prof_id}",
            json={
                "name": "acme-gh-app-file",
                "github_app_private_key_env": None,
                "github_app_private_key_file": "/var/run/secrets/eidos-factory/github-app/private-key.pem",
            },
            headers=admin_headers,
        )
        assert patched_prof.status_code == 200, patched_prof.text
        assert patched_prof.json()["name"] == "acme-gh-app-file"
        assert patched_prof.json()["github_app_private_key_env"] is None

        # Partial PATCH preserving omitted fields (renaming keeps github_app_* intact)
        renamed_prof = client.patch(
            f"/v1/admin/credentials/{gh_prof_id}",
            json={"name": "acme-gh-app-renamed"},
            headers=admin_headers,
        )
        assert renamed_prof.status_code == 200, renamed_prof.text
        assert renamed_prof.json()["github_app_id"] == 101
        assert renamed_prof.json()["github_app_installation_id"] == 202
        assert (
            renamed_prof.json()["github_app_private_key_file"]
            == "/var/run/secrets/eidos-factory/github-app/private-key.pem"
        )
        # Invalid partial transition (setting token_env on github_app profile without switching auth_kind) -> 400
        bad_partial = client.patch(
            f"/v1/admin/credentials/{gh_prof_id}",
            json={"token_env": "GITHUB_TOKEN"},
            headers=admin_headers,
        )
        assert bad_partial.status_code == 400

        # INT64_MAX + 1 rejected with 400
        too_big = 1 << 63
        for bad_int_payload in (
            {
                "name": "big-app-id",
                "forge": "github",
                "auth_kind": "github_app",
                "github_app_id": too_big,
                "github_app_installation_id": 1,
                "github_app_private_key_env": "GH_APP_KEY",
            },
            {
                "name": "big-install-id",
                "forge": "github",
                "auth_kind": "github_app",
                "github_app_id": 1,
                "github_app_installation_id": too_big,
                "github_app_private_key_env": "GH_APP_KEY",
            },
        ):
            assert client.post("/v1/admin/credentials", json=bad_int_payload, headers=admin_headers).status_code == 400
        assert (
            client.post(
                "/v1/admin/repos",
                json={"forge": "github", "slug": "acme/big-prof", "credential_profile_id": too_big},
                headers=admin_headers,
            ).status_code
            == 400
        )

        # PATCH /v1/admin/repos/{id} conflict (omitting token_env: null, or explicit conflict) and forge mismatch -> 400
        assert (
            client.patch(
                f"/v1/admin/repos/{repo_id}",
                json={"credential_profile_id": gh_prof_id},  # repo currently has token_env="GITHUB_TOKEN"
                headers=admin_headers,
            ).status_code
            == 400
        )
        assert (
            client.patch(
                f"/v1/admin/repos/{repo_id}",
                json={"credential_profile_id": gh_prof_id, "github_app_id": 99},
                headers=admin_headers,
            ).status_code
            == 400
        )
        assert (
            client.patch(
                f"/v1/admin/repos/{repo_id}",
                json={"credential_profile_id": gl_prof_id, "token_env": None},
                headers=admin_headers,
            ).status_code
            == 400
        )
        assert (
            client.patch(
                f"/v1/admin/repos/{repo_id}",
                json={"credential_profile_id": gh_prof_id, "token_env": "GITHUB_TOKEN"},
                headers=admin_headers,
            ).status_code
            == 400
        )

        # PATCH /v1/admin/discovery-sources/{id} invalid/denylisted/PEM webhook_token_env -> 400
        for bad_wh_env in ("DATABASE_URL", "UNAPPROVED_TOKEN", pem, "not-valid-env"):
            resp_bad_wh = client.patch(
                f"/v1/admin/discovery-sources/{disc_id}",
                json={"webhook_token_env": bad_wh_env},
                headers=admin_headers,
            )
            assert resp_bad_wh.status_code == 400, (bad_wh_env, resp_bad_wh.status_code, resp_bad_wh.text)

        # Cross-host origin mismatch on POST & PATCH /v1/admin/discovery-sources -> 400; equivalent origins succeed
        ghe_prof_resp = client.post(
            "/v1/admin/credentials",
            json={
                "name": "acme-ghe-app",
                "forge": "github",
                "auth_kind": "github_app",
                "api_base_url": "https://api.tenant.ghe.com.",
                "github_app_id": 303,
                "github_app_installation_id": 404,
                "github_app_private_key_env": "GH_APP_KEY",
            },
            headers=admin_headers,
        )
        assert ghe_prof_resp.status_code == 201, ghe_prof_resp.text
        ghe_prof_id = ghe_prof_resp.json()["id"]

        assert (
            client.post(
                "/v1/admin/discovery-sources",
                json={
                    "forge": "github",
                    "org_or_group": "evil-org",
                    "api_base_url": "https://evil.example.com/api/v3",
                    "credential_profile_id": ghe_prof_id,
                },
                headers=admin_headers,
            ).status_code
            == 400
        )
        equiv_src_resp = client.post(
            "/v1/admin/discovery-sources",
            json={
                "forge": "github",
                "org_or_group": "tenant-org",
                "api_base_url": "https://tenant.ghe.com",
                "credential_profile_id": ghe_prof_id,
            },
            headers=admin_headers,
        )
        assert equiv_src_resp.status_code == 201, equiv_src_resp.text
        equiv_src_id = equiv_src_resp.json()["id"]
        assert (
            client.patch(
                f"/v1/admin/discovery-sources/{equiv_src_id}",
                json={"api_base_url": "https://other.example.com/api/v3"},
                headers=admin_headers,
            ).status_code
            == 400
        )
        # GitLab origin mismatch rejected
        gl_custom_resp = client.post(
            "/v1/admin/credentials",
            json={
                "name": "acme-gl-custom",
                "forge": "gitlab",
                "auth_kind": "pat",
                "api_base_url": "https://gitlab-a.example.com/api/v4",
                "token_env": "GITLAB_TOKEN",
            },
            headers=admin_headers,
        )
        assert gl_custom_resp.status_code == 201, gl_custom_resp.text
        assert (
            client.post(
                "/v1/admin/discovery-sources",
                json={
                    "forge": "gitlab",
                    "org_or_group": "gl-group",
                    "api_base_url": "https://gitlab-b.example.com/api/v4",
                    "credential_profile_id": gl_custom_resp.json()["id"],
                },
                headers=admin_headers,
            ).status_code
            == 400
        )
        assert client.delete(f"/v1/admin/discovery-sources/{equiv_src_id}", headers=admin_headers).status_code == 200
        assert client.delete(f"/v1/admin/credentials/{ghe_prof_id}", headers=admin_headers).status_code == 200
        assert (
            client.delete(f"/v1/admin/credentials/{gl_custom_resp.json()['id']}", headers=admin_headers).status_code
            == 200
        )

        # POST /v1/admin/repos/bulk preserves existing auth when all 6 auth fields omitted, and clears on explicit null
        bulk_create_prof = client.post(
            "/v1/admin/repos/bulk",
            json={
                "repos": [
                    {
                        "forge": "github",
                        "slug": "acme/bulk-keep-auth",
                        "credential_profile_id": gh_prof_id,
                    }
                ]
            },
            headers=admin_headers,
        )
        assert bulk_create_prof.status_code == 200, bulk_create_prof.text
        bulk_repo_id = bulk_create_prof.json()["items"][0]["id"]
        bulk_update_no_auth = client.post(
            "/v1/admin/repos/bulk",
            json={
                "repos": [
                    {
                        "forge": "github",
                        "slug": "acme/bulk-keep-auth",
                        "default_branch": "release",
                    }
                ]
            },
            headers=admin_headers,
        )
        assert bulk_update_no_auth.status_code == 200, bulk_update_no_auth.text
        kept = client.get(f"/v1/admin/repos/{bulk_repo_id}", headers=admin_headers).json()
        assert kept["default_branch"] == "release"
        assert kept["credential_profile_id"] == gh_prof_id

        bulk_clear_auth = client.post(
            "/v1/admin/repos/bulk",
            json={
                "repos": [
                    {
                        "forge": "github",
                        "slug": "acme/bulk-keep-auth",
                        "credential_profile_id": None,
                    }
                ]
            },
            headers=admin_headers,
        )
        assert bulk_clear_auth.status_code == 200, bulk_clear_auth.text
        cleared = client.get(f"/v1/admin/repos/{bulk_repo_id}", headers=admin_headers).json()
        assert cleared["credential_profile_id"] is None
        assert cleared["auth_mode"] == "none"

        # Now delete succeeds
        del_ok = client.delete(f"/v1/admin/credentials/{gh_prof_id}", headers=admin_headers)
        assert del_ok.status_code == 200
        assert client.delete(f"/v1/admin/credentials/{gh_prof_id}", headers=admin_headers).status_code == 404

        # 7. Audit trail records create/update/delete with zero secret material
        audits = client.get("/v1/admin/audit?target_type=forge_credential", headers=admin_headers).json()["items"]
        actions = {ev["action"] for ev in audits}
        assert {"credential.create", "credential.update", "credential.delete"}.issubset(actions)
        assert pem not in str(audits)
