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
    extract_unverified_repo_slug,
    verify_and_parse_github_push,
    verify_and_parse_gitlab_push,
)
from factory_core.storage import FilesystemSnapshotStore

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


def test_webhook_rejects_disallowed_or_missing_secret_env(tmp_path: Path) -> None:
    """Webhook secret env vars outside ALLOWED_SECRET_ENVS or forbidden denylist are rejected with 403/503."""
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
    app = build_api_index_app(
        store=store,
        snapshot_store=fs_store,
        host_env={"DATABASE_URL": "postgresql://leak"},
    )
    payload = orjson.dumps(
        {
            "ref": "refs/heads/main",
            "after": "1234567890abcdef1234567890abcdef12345678",
            "repository": {"full_name": "acme/disallowed"},
        }
    )
    with TestClient(app) as client:
        # Forbidden control-plane env var -> 403 (never reads DATABASE_URL!)
        resp_forbidden = client.post(
            "/webhooks/github",
            content=payload,
            headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign_github(payload, "postgresql://leak")},
        )
        assert resp_forbidden.status_code == 403

        # Unconfigured global GitLab secret -> 503
        resp_missing = client.post(
            "/webhooks/gitlab",
            content=b"{}",
            headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "any"},
        )
        assert resp_missing.status_code == 503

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


def test_webhooks_multibranch_glob_and_independent_coalescing(tmp_path: Path) -> None:
    """Push webhooks matching tracked_branches enqueue per (repo_id, branch) without overwriting other branches."""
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
