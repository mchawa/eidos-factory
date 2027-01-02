"""Webhook route tests binding INV-API-WEBHOOK-COALESCED-ENQUEUE."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING, Any

import orjson
import pytest
from fastapi.testclient import TestClient

from api_index import build_api_index_app
from api_index.services.webhooks import (
    ForgeConfigurationError,
    ForgeWebhookAuthError,
    ForgeWebhookError,
    WebhookDeliveryCache,
    extract_unverified_repo_slug,
    extract_webhook_delivery_id,
    validate_webhook_auth_headers,
    verify_and_parse_github_push,
    verify_and_parse_gitlab_push,
)
from factory_core.db.types import SnapshotCreate
from factory_core.storage import FilesystemSnapshotStore, snapshot_object_key

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_tests_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


def _sign_github(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


@pytest.mark.invariant
def test_github_and_gitlab_push_webhooks_verify_and_coalesce_jobs(tmp_path: Path) -> None:
    """INV-API-WEBHOOK-COALESCED-ENQUEUE: verify signatures, body cap, secret-env policy, filtering, and coalescing."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")

    gh_repo = asyncio.run(
        store.create_repo(
            forge="github",
            slug="acme/service-a",
            default_branch="main",
            webhook_secret_env="CUSTOM_GH_HOOK_SECRET",
        )
    )
    gl_repo = asyncio.run(
        store.create_repo(
            forge="gitlab",
            slug="acme/group/service-b",
            default_branch="main",
        )
    )
    asyncio.run(
        store.create_repo(
            forge="github",
            slug="acme/disabled-repo",
            default_branch="main",
            index_enabled=False,
        )
    )

    host_env = {
        "CUSTOM_GH_HOOK_SECRET": "gh-repo-secret-value-1",
        "GITHUB_WEBHOOK_SECRET": "gh-global-secret-value-1",
        "GITLAB_WEBHOOK_TOKEN": "gl-global-token-value-1",
    }
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        host_env=host_env,
        allowed_secret_envs=frozenset({"CUSTOM_GH_HOOK_SECRET", "GITHUB_WEBHOOK_SECRET", "GITLAB_WEBHOOK_TOKEN"}),
        max_webhook_bytes=4096,
    )

    with TestClient(app) as client:
        # 1. Oversized webhook body (> max_webhook_bytes) rejected with 413
        oversized = b"{" + b"a" * 5000 + b"}"
        resp_413 = client.post(
            "/webhooks/github",
            content=oversized,
            headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(oversized, "x")},
        )
        assert resp_413.status_code == 413

        # 2. Invalid GitHub signature rejected with 401
        gh_payload_1 = orjson.dumps(
            {
                "ref": "refs/heads/main",
                "after": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "repository": {"full_name": "acme/service-a"},
            }
        )
        bad_sig = client.post(
            "/webhooks/github",
            content=gh_payload_1,
            headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(gh_payload_1, "wrong-secret")},
        )
        assert bad_sig.status_code == 401

        # 3. Valid GitHub default-branch push -> 202 queued
        ok_1 = client.post(
            "/webhooks/github",
            content=gh_payload_1,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(gh_payload_1, "gh-repo-secret-value-1"),
            },
        )
        assert ok_1.status_code == 202
        job_id_1 = ok_1.json()["job_id"]
        assert ok_1.json()["commit_sha"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

        # 4. Second rapid push to same repo coalesces into the SAME queued job_id with latest SHA
        gh_payload_2 = orjson.dumps(
            {
                "ref": "refs/heads/main",
                "after": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                "repository": {"full_name": "acme/service-a"},
            }
        )
        ok_2 = client.post(
            "/webhooks/github",
            content=gh_payload_2,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(gh_payload_2, "gh-repo-secret-value-1"),
            },
        )
        assert ok_2.status_code == 202
        assert ok_2.json()["job_id"] == job_id_1
        queued_jobs = asyncio.run(store.list_jobs(repo_id=gh_repo.id, status="queued"))
        assert len(queued_jobs) == 1
        assert queued_jobs[0].requested_sha == "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

        # 5. Non-default branch push ignored (200)
        feature_payload = orjson.dumps(
            {
                "ref": "refs/heads/feature/demo",
                "after": "cccccccccccccccccccccccccccccccccccccccc",
                "repository": {"full_name": "acme/service-a"},
            }
        )
        ignored_branch = client.post(
            "/webhooks/github",
            content=feature_payload,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(feature_payload, "gh-repo-secret-value-1"),
            },
        )
        assert ignored_branch.status_code == 200
        assert ignored_branch.json()["status"] == "ignored"
        assert ignored_branch.json()["reason"] == "untracked_branch"

        # 6. Tag push and branch deletion ignored (200)
        tag_payload = orjson.dumps(
            {
                "ref": "refs/tags/v1.0.0",
                "after": "dddddddddddddddddddddddddddddddddddddddd",
                "repository": {"full_name": "acme/service-a"},
            }
        )
        ignored_tag = client.post(
            "/webhooks/github",
            content=tag_payload,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(tag_payload, "gh-repo-secret-value-1"),
            },
        )
        assert ignored_tag.status_code == 200
        assert ignored_tag.json()["status"] == "ignored"

        # 7. Disabled repo ignored (200)
        disabled_payload = orjson.dumps(
            {
                "ref": "refs/heads/main",
                "after": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                "repository": {"full_name": "acme/disabled-repo"},
            }
        )
        ignored_disabled = client.post(
            "/webhooks/github",
            content=disabled_payload,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(disabled_payload, "gh-global-secret-value-1"),
            },
        )
        assert ignored_disabled.status_code == 200
        assert ignored_disabled.json()["reason"] == "repository_indexing_disabled"

        # 8. Unregistered repo ignored (200)
        unknown_payload = orjson.dumps(
            {
                "ref": "refs/heads/main",
                "after": "ffffffffffffffffffffffffffffffffffffffff",
                "repository": {"full_name": "acme/unregistered"},
            }
        )
        ignored_unknown = client.post(
            "/webhooks/github",
            content=unknown_payload,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(unknown_payload, "gh-global-secret-value-1"),
            },
        )
        assert ignored_unknown.status_code == 200
        assert ignored_unknown.json()["reason"] == "repository_not_registered"

        # 9. GitLab push webhook: bad token -> 401; valid token -> 202 coalesced
        gl_payload = orjson.dumps(
            {
                "object_kind": "push",
                "ref": "refs/heads/main",
                "after": "1234567890abcdef1234567890abcdef12345678",
                "project": {"path_with_namespace": "acme/group/service-b"},
            }
        )
        assert (
            client.post(
                "/webhooks/gitlab",
                content=gl_payload,
                headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "wrong-token"},
            ).status_code
            == 401
        )
        gl_ok = client.post(
            "/webhooks/gitlab",
            content=gl_payload,
            headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-global-token-value-1"},
        )
        assert gl_ok.status_code == 202
        assert gl_ok.json()["repo_id"] == gl_repo.id

    # 10. Multi-branch tracked_branches glob matching & independent per-(repo_id, branch) coalescing
    _assert_webhooks_multibranch_glob_and_coalescing(tmp_path / "multibranch")


def test_webhook_rejects_disallowed_or_missing_secret_env(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """H1: Pre-auth secret resolution failures return uniform 401 (never 403/503 oracle) and log details server-side."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    asyncio.run(
        store.create_repo(
            forge="github",
            slug="acme/disallowed",
            default_branch="main",
            webhook_secret_env="DATABASE_URL",
        )
    )
    asyncio.run(
        store.create_repo(
            forge="github",
            slug="acme/missing-secret-repo",
            default_branch="main",
            webhook_secret_env="UNSET_REPO_HOOK_SECRET",
        )
    )
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        host_env={"DATABASE_URL": "postgresql://leak", "GITHUB_WEBHOOK_SECRET": "gh-global-secret"},
        allowed_secret_envs=frozenset({"GITHUB_WEBHOOK_SECRET", "UNSET_REPO_HOOK_SECRET"}),
    )
    payload = orjson.dumps(
        {
            "ref": "refs/heads/main",
            "after": "1234567890abcdef1234567890abcdef12345678",
            "repository": {"full_name": "acme/disallowed"},
        }
    )
    missing_secret_payload = orjson.dumps(
        {
            "ref": "refs/heads/main",
            "after": "1234567890abcdef1234567890abcdef12345678",
            "repository": {"full_name": "acme/missing-secret-repo"},
        }
    )
    unregistered_payload = orjson.dumps(
        {
            "ref": "refs/heads/main",
            "after": "1234567890abcdef1234567890abcdef12345678",
            "repository": {"full_name": "acme/unregistered"},
        }
    )
    with caplog.at_level("WARNING", logger="api_index.api.routes_webhooks"), TestClient(app) as client:
        # Forbidden control-plane env var -> uniform 401 (never reads DATABASE_URL, no 403 oracle!)
        resp_forbidden = client.post(
            "/webhooks/github",
            content=payload,
            headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(payload, "postgresql://leak")},
        )
        assert resp_forbidden.status_code == 401
        assert "DATABASE_URL" not in resp_forbidden.text

        # Missing per-repo secret env -> identical 401 body as bad signature on unregistered repo (zero body oracle!)
        resp_missing_repo_secret = client.post(
            "/webhooks/github",
            content=missing_secret_payload,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(missing_secret_payload, "dummy"),
            },
        )
        resp_bad_sig_unregistered = client.post(
            "/webhooks/github",
            content=unregistered_payload,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(unregistered_payload, "dummy"),
            },
        )
        assert resp_missing_repo_secret.status_code == 401
        assert resp_bad_sig_unregistered.status_code == 401
        assert resp_forbidden.json() == {"error": "Webhook authentication failed."}
        assert resp_missing_repo_secret.json() == resp_bad_sig_unregistered.json() == resp_forbidden.json()

        # Unconfigured global GitLab secret -> uniform 401 (no 503 oracle!)
        resp_missing = client.post(
            "/webhooks/gitlab",
            content=b"{}",
            headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "any"},
        )
        assert resp_missing.status_code == 401
        assert resp_missing.json() == {"error": "Webhook authentication failed."}
        assert "GITLAB_WEBHOOK_TOKEN" not in resp_missing.text

    assert any("DATABASE_URL" in rec.getMessage() for rec in caplog.records)
    assert any("UNSET_REPO_HOOK_SECRET" in rec.getMessage() for rec in caplog.records)
    assert any("GITLAB_WEBHOOK_TOKEN" in rec.getMessage() for rec in caplog.records)

    # Signed malformed JSON payload -> 400
    app_malformed = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        host_env={"GITHUB_WEBHOOK_SECRET": "gh-sec"},
    )
    with TestClient(app_malformed) as client:
        bad_body = b"not-json"
        resp_bad = client.post(
            "/webhooks/github",
            content=bad_body,
            headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(bad_body, "gh-sec")},
        )
        assert resp_bad.status_code == 400


def test_webhook_preauth_db_avoidance_slug_validation_dedup_shortcircuit_and_concurrent_delete(
    tmp_path: Path,
) -> None:
    """Verify H1 (no DB lookup on missing/malformed auth or NUL/invalid slug), M5 (concurrent delete KeyError),
    and L-API-4 (bounded TTL delivery dedup + already-indexed SHA short-circuit).
    """

    class _SpyWebhookStore(InMemoryApiIndexRepository):
        def __init__(self) -> None:
            super().__init__()
            self.slug_lookups: list[tuple[str, str]] = []
            self.enqueue_calls = 0
            self.raise_key_error_on_enqueue = False

        async def get_repo_by_forge_slug(self, forge, slug):  # type: ignore[override]
            self.slug_lookups.append((forge, slug))
            return await super().get_repo_by_forge_slug(forge, slug)

        async def enqueue_job(self, repo_id, **kwargs):  # type: ignore[override]
            self.enqueue_calls += 1
            if self.raise_key_error_on_enqueue:
                raise KeyError(f"Repository {repo_id} not found.")
            return await super().enqueue_job(repo_id, **kwargs)

    store = _SpyWebhookStore()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    repo = asyncio.run(store.create_repo(forge="github", slug="acme/hardened", default_branch="main"))
    gl_repo = asyncio.run(store.create_repo(forge="gitlab", slug="acme/gl-hardened", default_branch="main"))

    # Seed an already-indexed latest snapshot on main for acme/hardened
    indexed_sha = "1" * 40
    digest = hashlib.sha256(b"idx").hexdigest()
    asyncio.run(
        store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo.id,
                commit_sha=indexed_sha,
                branch="main",
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                uncompressed_bytes=3,
                zstd_object_key=snapshot_object_key(
                    repo_id=repo.id,
                    commit_sha=indexed_sha,
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    encoding="zstd",
                ),
                zstd_sha256=digest,
                zstd_bytes=3,
                gzip_object_key=snapshot_object_key(
                    repo_id=repo.id,
                    commit_sha=indexed_sha,
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    encoding="gzip",
                ),
                gzip_sha256=digest,
                gzip_bytes=3,
            ),
            update_latest=True,
        )
    )

    mono_now = [100.0]
    dedup_cache = WebhookDeliveryCache(max_entries=2, ttl_seconds=60.0, monotonic_clock=lambda: mono_now[0])
    host_env = {"GITHUB_WEBHOOK_SECRET": "gh-sec", "GITLAB_WEBHOOK_TOKEN": "gl-tok"}
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        host_env=host_env,
        allowed_secret_envs=frozenset(host_env.keys()),
        webhook_dedup_cache=dedup_cache,
    )

    # Unit checks for validate_webhook_auth_headers, extract_unverified_repo_slug, extract_webhook_delivery_id, cache
    for bad_gh_sig in ("", "sha256=", "sha256=short", "md5=" + "a" * 64, "sha256=" + "g" * 64):
        with pytest.raises(ForgeWebhookAuthError):
            validate_webhook_auth_headers("github", {"X-Hub-Signature-256": bad_gh_sig})
    for bad_gl_tok in ("", "   ", "tok\x00bad", "tok\nbad"):
        with pytest.raises(ForgeWebhookAuthError):
            validate_webhook_auth_headers("gitlab", {"X-Gitlab-Token": bad_gl_tok})
    assert (
        extract_unverified_repo_slug("github", orjson.dumps({"repository": {"full_name": "acme/bad\x00slug"}})) is None
    )
    assert extract_unverified_repo_slug("github", orjson.dumps({"repository": {"full_name": "../etc/passwd"}})) is None
    assert extract_webhook_delivery_id("github", {"X-GitHub-Delivery": "deliv-1"}) == "deliv-1"
    assert extract_webhook_delivery_id("github", {"X-GitHub-Delivery": "bad\x00id"}) is None
    assert extract_webhook_delivery_id("gitlab", {"X-Gitlab-Event-UUID": "uuid-1"}) == "uuid-1"

    with TestClient(app) as client:
        valid_body = orjson.dumps(
            {
                "ref": "refs/heads/main",
                "after": "2" * 40,
                "repository": {"full_name": "acme/hardened"},
            }
        )
        # 1. Missing or malformed signature / blank token rejected 401 with ZERO DB queries!
        store.slug_lookups.clear()
        assert (
            client.post("/webhooks/github", content=valid_body, headers={"X-GitHub-Event": "push"}).status_code == 401
        )
        assert (
            client.post(
                "/webhooks/github",
                content=valid_body,
                headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=not64hex"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/webhooks/gitlab",
                content=valid_body,
                headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "   "},
            ).status_code
            == 401
        )
        assert store.slug_lookups == []

        # 2. NUL-byte / traversal slug never reaches PostgreSQL lookup; signed invalid slug returns 400!
        nul_body = orjson.dumps(
            {
                "ref": "refs/heads/main",
                "after": "2" * 40,
                "repository": {"full_name": "acme/evil\x00slug"},
            }
        )
        assert (
            client.post(
                "/webhooks/github",
                content=nul_body,
                headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(nul_body, "wrong")},
            ).status_code
            == 401
        )
        assert store.slug_lookups == []

        assert (
            client.post(
                "/webhooks/github",
                content=nul_body,
                headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(nul_body, "gh-sec")},
            ).status_code
            == 400
        )
        assert store.slug_lookups == []

        # 3. L-API-4: Push SHA already matching branch's latest snapshot short-circuits without enqueueing!
        already_body = orjson.dumps(
            {
                "ref": "refs/heads/main",
                "after": indexed_sha,
                "repository": {"full_name": "acme/hardened"},
            }
        )
        store.enqueue_calls = 0
        resp_already = client.post(
            "/webhooks/github",
            content=already_body,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(already_body, "gh-sec"),
                "X-GitHub-Delivery": "delivery-already-1",
            },
        )
        assert resp_already.status_code == 200
        assert resp_already.json()["reason"] == "already_indexed"
        assert store.enqueue_calls == 0

        # 4. L-API-4: Unauthenticated request CANNOT poison a delivery ID; verified delivery deduplicates within TTL!
        assert (
            client.post(
                "/webhooks/github",
                content=valid_body,
                headers={
                    "X-GitHub-Event": "push",
                    "X-Hub-Signature-256": _sign_github(valid_body, "wrong"),
                    "X-GitHub-Delivery": "delivery-real-1",
                },
            ).status_code
            == 401
        )
        resp_first = client.post(
            "/webhooks/github",
            content=valid_body,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(valid_body, "gh-sec"),
                "X-GitHub-Delivery": "delivery-real-1",
            },
        )
        assert resp_first.status_code == 202
        assert store.enqueue_calls == 1

        resp_dup = client.post(
            "/webhooks/github",
            content=valid_body,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(valid_body, "gh-sec"),
                "X-GitHub-Delivery": "delivery-real-1",
            },
        )
        assert resp_dup.status_code == 200
        assert resp_dup.json()["reason"] == "duplicate_delivery"
        assert store.enqueue_calls == 1

        # After TTL expires, same delivery ID is accepted again; cache stays bounded to max_entries=2
        mono_now[0] += 61.0
        resp_after_ttl = client.post(
            "/webhooks/github",
            content=valid_body,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(valid_body, "gh-sec"),
                "X-GitHub-Delivery": "delivery-real-1",
            },
        )
        assert resp_after_ttl.status_code == 202
        assert dedup_cache.size <= 2

        # GitLab X-Gitlab-Event-UUID dedup
        gl_body = orjson.dumps(
            {
                "object_kind": "push",
                "ref": "refs/heads/main",
                "after": "3" * 40,
                "project": {"path_with_namespace": gl_repo.slug},
            }
        )
        gl_1 = client.post(
            "/webhooks/gitlab",
            content=gl_body,
            headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-tok", "X-Gitlab-Event-UUID": "gl-uuid-1"},
        )
        assert gl_1.status_code == 202
        gl_2 = client.post(
            "/webhooks/gitlab",
            content=gl_body,
            headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-tok", "X-Gitlab-Event-UUID": "gl-uuid-1"},
        )
        assert gl_2.status_code == 200
        assert gl_2.json()["reason"] == "duplicate_delivery"

        # 5. M5: Concurrent repo deletion (KeyError on enqueue_job) returns clean 200 ignored (never 500)!
        store.raise_key_error_on_enqueue = True
        resp_conc_del = client.post(
            "/webhooks/github",
            content=valid_body,
            headers={
                "X-GitHub-Event": "push",
                "X-Hub-Signature-256": _sign_github(valid_body, "gh-sec"),
                "X-GitHub-Delivery": "delivery-conc-del",
            },
        )
        store.raise_key_error_on_enqueue = False
        assert resp_conc_del.status_code == 200
        assert resp_conc_del.json()["reason"] == "repository_not_registered"


def test_webhook_parsers_unit_edge_cases() -> None:
    """Exercise direct GitHub and GitLab webhook parser edge cases in api_index.services.webhooks."""
    assert extract_unverified_repo_slug("github", b"bad") is None
    assert extract_unverified_repo_slug("github", b"[]") is None
    assert (
        extract_unverified_repo_slug("gitlab", orjson.dumps({"project": {"path_with_namespace": "Org/Repo"}}))
        == "org/repo"
    )

    with pytest.raises(ForgeConfigurationError):
        verify_and_parse_github_push(headers={}, raw_body=b"{}", secret="   ")
    with pytest.raises(ForgeConfigurationError):
        verify_and_parse_gitlab_push(headers={}, raw_body=b"{}", token="   ")
    with pytest.raises(ForgeWebhookAuthError):
        verify_and_parse_github_push(headers={"X-Hub-Signature-256": "invalid"}, raw_body=b"{}", secret="sec")

    # Non-object JSON raises ForgeWebhookError
    arr_body = b"[1, 2]"
    with pytest.raises(ForgeWebhookError):
        verify_and_parse_github_push(
            headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(arr_body, "sec")},
            raw_body=arr_body,
            secret="sec",
        )

    # GitHub deleted / zero SHA / bad branch / missing repo slug -> None
    for body_dict in (
        {"deleted": True, "ref": "refs/heads/main", "after": "a" * 40, "repository": {"full_name": "a/b"}},
        {"ref": "refs/heads/-bad", "after": "a" * 40, "repository": {"full_name": "a/b"}},
        {"ref": "refs/heads/main", "after": "0" * 40, "repository": {"full_name": "a/b"}},
        {"ref": "refs/heads/main", "after": "a" * 40, "repository": {}},
    ):
        raw = orjson.dumps(body_dict)
        assert (
            verify_and_parse_github_push(
                headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(raw, "sec")},
                raw_body=raw,
                secret="sec",
            )
            is None
        )

    # GitLab checkout_sha fallback, tag/zero-sha/non-push ignores
    gl_checkout = orjson.dumps(
        {
            "object_kind": "push",
            "ref": "refs/heads/main",
            "checkout_sha": "1234567890abcdef1234567890abcdef12345678",
            "project": {"path_with_namespace": "Acme/Sub/App"},
        }
    )
    ev = verify_and_parse_gitlab_push(
        headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "tok"},
        raw_body=gl_checkout,
        token="tok",
    )
    assert (
        ev is not None
        and ev.repo_slug == "acme/sub/app"
        and ev.commit_sha == "1234567890abcdef1234567890abcdef12345678"
    )

    for gl_ignored in (
        {
            "object_kind": "tag_push",
            "ref": "refs/tags/v1",
            "after": "a" * 40,
            "project": {"path_with_namespace": "a/b"},
        },
        {"object_kind": "push", "ref": "refs/tags/v1", "after": "a" * 40, "project": {"path_with_namespace": "a/b"}},
        {"object_kind": "push", "ref": "refs/heads/-bad", "after": "a" * 40, "project": {"path_with_namespace": "a/b"}},
        {"object_kind": "push", "ref": "refs/heads/main", "after": "0" * 40, "project": {"path_with_namespace": "a/b"}},
        {"object_kind": "push", "ref": "refs/heads/main", "after": "a" * 40, "project": {}},
    ):
        assert (
            verify_and_parse_gitlab_push(
                headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "tok"},
                raw_body=orjson.dumps(gl_ignored),
                token="tok",
            )
            is None
        )
    assert (
        verify_and_parse_gitlab_push(
            headers={"X-Gitlab-Event": "Merge Request Hook", "X-Gitlab-Token": "tok"},
            raw_body=gl_checkout,
            token="tok",
        )
        is None
    )


def _assert_webhooks_multibranch_glob_and_coalescing(tmp_path: Path) -> None:
    """Shared assertions for multi-branch tracked_branches glob matching and independent per-branch coalescing."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    gh_repo = asyncio.run(
        store.create_repo(
            forge="github",
            slug="acme/multi-gh",
            default_branch="main",
            tracked_branches=["main", "release/*"],
        )
    )
    gl_repo = asyncio.run(
        store.create_repo(
            forge="gitlab",
            slug="acme/multi-gl",
            default_branch="main",
            tracked_branches=["main", "release/*"],
        )
    )
    host_env = {
        "GITHUB_WEBHOOK_SECRET": "gh-secret",
        "GITLAB_WEBHOOK_TOKEN": "gl-secret",
    }
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        host_env=host_env,
        allowed_secret_envs=frozenset(host_env.keys()),
    )

    with TestClient(app) as client:

        def _post_gh(ref: str, after: str) -> Any:
            body = orjson.dumps(
                {
                    "ref": ref,
                    "after": after,
                    "repository": {"full_name": "acme/multi-gh"},
                }
            )
            return client.post(
                "/webhooks/github",
                content=body,
                headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(body, "gh-secret")},
            )

        r_main = _post_gh("refs/heads/main", "1" * 40)
        r_rel1 = _post_gh("refs/heads/release/2.x", "2" * 40)
        r_rel2 = _post_gh("refs/heads/release/2.x", "3" * 40)
        assert r_main.status_code == 202
        assert r_rel1.status_code == 202
        assert r_rel2.status_code == 202
        # Distinct queued job IDs across main and release/2.x; coalesced on repeated release/2.x push!
        assert r_rel1.json()["job_id"] != r_main.json()["job_id"]
        assert r_rel2.json()["job_id"] == r_rel1.json()["job_id"]

        jobs = {j.branch: j for j in asyncio.run(store.list_jobs(repo_id=gh_repo.id, status="queued"))}
        assert set(jobs.keys()) == {"main", "release/2.x"}
        assert jobs["main"].requested_sha == "1" * 40
        assert jobs["release/2.x"].requested_sha == "3" * 40

        # Wrong case, extra slash, tag, and branch deletion are ignored
        for bad_ref, sha in (
            ("refs/heads/Release/2.x", "4" * 40),
            ("refs/heads/release/2.x/hotfix", "5" * 40),
            ("refs/heads/feature/demo", "6" * 40),
            ("refs/tags/v2.0.0", "7" * 40),
            ("refs/heads/release/2.x", "0" * 40),
        ):
            ignored = _post_gh(bad_ref, sha)
            assert ignored.status_code == 200
            assert ignored.json()["status"] == "ignored"

        # GitLab push matching release/* queues independently
        gl_body = orjson.dumps(
            {
                "object_kind": "push",
                "ref": "refs/heads/release/3.0",
                "after": "8" * 40,
                "project": {"path_with_namespace": "acme/multi-gl"},
            }
        )
        gl_resp = client.post(
            "/webhooks/gitlab",
            content=gl_body,
            headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-secret"},
        )
        assert gl_resp.status_code == 202
        gl_jobs = asyncio.run(store.list_jobs(repo_id=gl_repo.id, status="queued"))
        assert len(gl_jobs) == 1 and gl_jobs[0].branch == "release/3.0"


def test_webhooks_multibranch_glob_and_independent_coalescing(tmp_path: Path) -> None:
    """Push webhooks matching tracked_branches enqueue per (repo_id, branch) without overwriting other branches."""
    _assert_webhooks_multibranch_glob_and_coalescing(tmp_path)
