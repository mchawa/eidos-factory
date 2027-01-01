"""Client API tests binding INV-API-SNAPSHOT-READ-ONLY-SCOPED."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from api_index import build_api_index_app
from api_index.services.auth import generate_api_token
from factory_core.db.types import SnapshotCreate
from factory_core.storage import FilesystemSnapshotStore, S3Config, S3SnapshotStore, snapshot_object_key

if TYPE_CHECKING:
    from fakes import InMemoryApiIndexRepository
else:
    _fakes_spec = importlib.util.spec_from_file_location("_api_index_tests_fakes", Path(__file__).with_name("fakes.py"))
    assert _fakes_spec is not None and _fakes_spec.loader is not None
    _fakes_mod = importlib.util.module_from_spec(_fakes_spec)
    _fakes_spec.loader.exec_module(_fakes_mod)
    InMemoryApiIndexRepository = _fakes_mod.InMemoryApiIndexRepository


async def _seed_two_repos_with_snapshots(
    store: InMemoryApiIndexRepository,
    snap_store: FilesystemSnapshotStore | None,
) -> tuple[int, int, str, str, bytes, bytes]:
    repo_a = await store.create_repo(forge="github", slug="acme/alpha", default_branch="main")
    repo_b = await store.create_repo(forge="github", slug="acme/beta", default_branch="main")
    await store.create_repo(forge="github", slug="acme/disabled", default_branch="main", enabled=False)

    uncompressed = b"sqlite-snapshot-payload-v1"
    uncomp_sha = hashlib.sha256(uncompressed).hexdigest()
    zstd_bytes = b"ZSTD_COMPRESSED_BYTES_ALPHA"
    gzip_bytes = b"GZIP_COMPRESSED_BYTES_ALPHA"
    zstd_sha = hashlib.sha256(zstd_bytes).hexdigest()
    gzip_sha = hashlib.sha256(gzip_bytes).hexdigest()

    sha_old = "1111111111111111111111111111111111111111"
    sha_latest = "2222222222222222222222222222222222222222"

    old_zstd_key = snapshot_object_key(
        repo_id=repo_a.id,
        commit_sha=sha_old,
        schema_version="4",
        embedding_schema_version="",
        uncompressed_sha256=uncomp_sha,
        encoding="zstd",
    )
    old_gzip_key = snapshot_object_key(
        repo_id=repo_a.id,
        commit_sha=sha_old,
        schema_version="4",
        embedding_schema_version="",
        uncompressed_sha256=uncomp_sha,
        encoding="gzip",
    )
    latest_zstd_key = snapshot_object_key(
        repo_id=repo_a.id,
        commit_sha=sha_latest,
        schema_version="4",
        embedding_schema_version="harrier-v1",
        uncompressed_sha256=uncomp_sha,
        encoding="zstd",
    )
    latest_gzip_key = snapshot_object_key(
        repo_id=repo_a.id,
        commit_sha=sha_latest,
        schema_version="4",
        embedding_schema_version="harrier-v1",
        uncompressed_sha256=uncomp_sha,
        encoding="gzip",
    )

    if snap_store is not None:
        await snap_store.put_object_bytes(old_zstd_key, zstd_bytes)
        await snap_store.put_object_bytes(old_gzip_key, gzip_bytes)
        await snap_store.put_object_bytes(latest_zstd_key, zstd_bytes)
        await snap_store.put_object_bytes(latest_gzip_key, gzip_bytes)

    await store.commit_snapshot(
        SnapshotCreate(
            repo_id=repo_a.id,
            commit_sha=sha_old,
            branch="main",
            schema_version="4",
            embedding_schema_version="",
            uncompressed_sha256=uncomp_sha,
            uncompressed_bytes=len(uncompressed),
            zstd_object_key=old_zstd_key,
            zstd_sha256=zstd_sha,
            zstd_bytes=len(zstd_bytes),
            gzip_object_key=old_gzip_key,
            gzip_sha256=gzip_sha,
            gzip_bytes=len(gzip_bytes),
            has_embeddings=False,
        ),
        update_latest=True,
    )
    await store.commit_snapshot(
        SnapshotCreate(
            repo_id=repo_a.id,
            commit_sha=sha_latest,
            branch="main",
            schema_version="4",
            embedding_schema_version="harrier-v1",
            uncompressed_sha256=uncomp_sha,
            uncompressed_bytes=len(uncompressed),
            zstd_object_key=latest_zstd_key,
            zstd_sha256=zstd_sha,
            zstd_bytes=len(zstd_bytes),
            gzip_object_key=latest_gzip_key,
            gzip_sha256=gzip_sha,
            gzip_bytes=len(gzip_bytes),
            has_embeddings=True,
        ),
        update_latest=True,
    )
    return repo_a.id, repo_b.id, sha_old, sha_latest, zstd_bytes, gzip_bytes


@pytest.mark.invariant
def test_snapshot_scoped_auth_etag_headers_and_presign_redirect(tmp_path: Path) -> None:
    """INV-API-SNAPSHOT-READ-ONLY-SCOPED: scoped repo auth, ETag/304 before 302, X-Eidos-* headers, and read-only."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snapshots")
    repo_a_id, repo_b_id, sha_old, sha_latest, zstd_bytes, gzip_bytes = asyncio.run(
        _seed_two_repos_with_snapshots(store, fs_store)
    )

    scoped_plain, scoped_prefix, scoped_hash = generate_api_token("read")
    all_plain, all_prefix, all_hash = generate_api_token("read")
    asyncio.run(
        store.create_api_token(
            name="alpha-reader",
            token_prefix=scoped_prefix,
            token_hash=scoped_hash,
            role="read",
            scope_mode="selected_repos",
            repo_ids=[repo_a_id],
        )
    )
    asyncio.run(
        store.create_api_token(
            name="all-reader",
            token_prefix=all_prefix,
            token_hash=all_hash,
            role="read",
            scope_mode="all_repos",
        )
    )

    app = build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="bootstrap-admin-test-tok")
    with TestClient(app) as client:
        # Unauthenticated rejected
        assert client.get("/v1/repos").status_code == 401
        assert client.get(f"/v1/repos/{repo_a_id}/index-snapshot").status_code == 401

        # Scoped read token sees ONLY authorized enabled repo_a
        resp = client.get("/v1/repos", headers={"Authorization": f"Bearer {scoped_plain}"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert [item["slug"] for item in body["items"]] == ["acme/alpha"]
        assert body["items"][0]["latest_snapshot"]["commit_sha"] == sha_latest

        # All-repos read token sees enabled repos only (excludes disabled repo)
        resp_all = client.get("/v1/repos", headers={"Authorization": f"Bearer {all_plain}"})
        assert resp_all.status_code == 200
        assert [item["slug"] for item in resp_all.json()["items"]] == ["acme/alpha", "acme/beta"]

        # Scoped token forbidden (403) on repo_b AND on nonexistent repo (no existence oracle)
        assert (
            client.get(
                f"/v1/repos/{repo_b_id}/index-snapshot",
                headers={"Authorization": f"Bearer {scoped_plain}"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/v1/repos/99999/index-snapshot",
                headers={"Authorization": f"Bearer {scoped_plain}"},
            ).status_code
            == 403
        )

        # 200 streaming download (latest, zstd) with full X-Eidos-* headers and no-cache
        snap_resp = client.get(
            f"/v1/repos/{repo_a_id}/index-snapshot?sha=latest&encoding=zstd",
            headers={"Authorization": f"Bearer {scoped_plain}"},
        )
        assert snap_resp.status_code == 200
        assert snap_resp.content == zstd_bytes
        assert snap_resp.headers["cache-control"] == "no-cache"
        assert snap_resp.headers["content-length"] == str(len(zstd_bytes))
        assert snap_resp.headers["x-eidos-repo-id"] == str(repo_a_id)
        assert snap_resp.headers["x-eidos-branch"] == "main"
        assert snap_resp.headers["x-eidos-commit-sha"] == sha_latest
        assert snap_resp.headers["x-eidos-snapshot-encoding"] == "zstd"
        assert snap_resp.headers["x-eidos-snapshot-wire-sha256"] == hashlib.sha256(zstd_bytes).hexdigest()
        assert snap_resp.headers["x-eidos-schema-version"] == "4"
        assert snap_resp.headers["x-eidos-embedding-schema-version"] == "harrier-v1"
        assert snap_resp.headers["x-eidos-has-embeddings"] == "true"
        etag = snap_resp.headers["etag"]

        # 200 streaming download (pinned SHA, gzip) with immutable Cache-Control
        gzip_resp = client.get(
            f"/v1/repos/{repo_a_id}/index-snapshot?sha={sha_old}&encoding=gzip",
            headers={"Authorization": f"Bearer {scoped_plain}"},
        )
        assert gzip_resp.status_code == 200
        assert gzip_resp.content == gzip_bytes
        assert gzip_resp.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert gzip_resp.headers["x-eidos-commit-sha"] == sha_old
        assert gzip_resp.headers["x-eidos-snapshot-encoding"] == "gzip"
        assert gzip_resp.headers["x-eidos-has-embeddings"] == "false"

        # If-None-Match -> 304 Not Modified with ETag and X-Eidos-* headers
        resp_304 = client.get(
            f"/v1/repos/{repo_a_id}/index-snapshot?sha=latest&encoding=zstd",
            headers={"Authorization": f"Bearer {scoped_plain}", "If-None-Match": etag},
        )
        assert resp_304.status_code == 304
        assert resp_304.content == b""
        assert resp_304.headers["etag"] == etag
        assert resp_304.headers["x-eidos-commit-sha"] == sha_latest

        # Weak ETag and wildcard If-None-Match also match
        assert (
            client.get(
                f"/v1/repos/{repo_a_id}/index-snapshot",
                headers={"Authorization": f"Bearer {scoped_plain}", "If-None-Match": f"W/{etag}"},
            ).status_code
            == 304
        )

        # Read-only enforcement: PUT / POST / PATCH / DELETE rejected with 405
        for method in ("PUT", "POST", "PATCH", "DELETE"):
            write_resp = client.request(
                method,
                f"/v1/repos/{repo_a_id}/index-snapshot",
                headers={"Authorization": f"Bearer {scoped_plain}"},
                content=b"forbidden-upload",
            )
            assert write_resp.status_code == 405

    # Now verify S3 302 presigned redirect with S3_PUBLIC_ENDPOINT_URL AND If-None-Match evaluated FIRST!
    asyncio.run(store.update_server_settings(presigned_redirect_enabled=True, presigned_ttl_seconds=180))
    s3_store = S3SnapshotStore(
        S3Config(
            endpoint_url="http://rustfs.internal:9000",
            public_endpoint_url="https://snapshots.example.com",
            bucket="eidos-snapshots",
            access_key_id="test-access-key",
            secret_access_key="test-secret-key",
            region="us-east-1",
            force_path_style=True,
        )
    )
    app_s3 = build_api_index_app(store=store, snapshot_store=s3_store, bootstrap_admin_token="bootstrap-admin-test-tok")
    with TestClient(app_s3) as client:
        # If-None-Match MUST return 304 BEFORE generating a 302 presigned redirect!
        not_mod = client.get(
            f"/v1/repos/{repo_a_id}/index-snapshot?sha=latest&encoding=zstd",
            headers={"Authorization": f"Bearer {scoped_plain}", "If-None-Match": etag},
            follow_redirects=False,
        )
        assert not_mod.status_code == 304
        assert "location" not in not_mod.headers

        # Without If-None-Match -> 302 presigned redirect signed against S3_PUBLIC_ENDPOINT_URL
        redir = client.get(
            f"/v1/repos/{repo_a_id}/index-snapshot?sha=latest&encoding=zstd",
            headers={"Authorization": f"Bearer {scoped_plain}"},
            follow_redirects=False,
        )
        assert redir.status_code == 302
        assert redir.headers["cache-control"] == "private, no-store"
        location = redir.headers["location"]
        assert location.startswith("https://snapshots.example.com/eidos-snapshots/snapshots/repo-")
        assert "X-Amz-Signature=" in location
        assert "X-Amz-Expires=180" in location
        # All X-Eidos-* and ETag headers emitted on 302 too
        assert redir.headers["etag"] == etag
        assert redir.headers["x-eidos-repo-id"] == str(repo_a_id)
        assert redir.headers["x-eidos-commit-sha"] == sha_latest
        assert redir.headers["x-eidos-snapshot-sha256"] == etag.strip('"')
        assert redir.headers["x-eidos-snapshot-wire-sha256"] == hashlib.sha256(zstd_bytes).hexdigest()
        assert redir.headers["x-eidos-snapshot-encoding"] == "zstd"
        assert redir.headers["x-eidos-snapshot-uncompressed-bytes"] == str(len(b"sqlite-snapshot-payload-v1"))
        assert redir.headers["x-eidos-schema-version"] == "4"
        assert redir.headers["x-eidos-embedding-schema-version"] == "harrier-v1"
        assert redir.headers["x-eidos-has-embeddings"] == "true"


def test_snapshot_validation_and_missing_artifact_errors(tmp_path: Path) -> None:
    """Verify invalid params (400), missing repo/snapshot (404), and missing backing object (404)."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "empty-snaps")
    repo_a_id, repo_b_id, _sha_old, _sha_latest, _z, _g = asyncio.run(_seed_two_repos_with_snapshots(store, None))
    app = build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="admin-tok")

    with TestClient(app) as client:
        headers = {"Authorization": "Bearer admin-tok"}
        assert client.get("/v1/repos/abc/index-snapshot", headers=headers).status_code == 400
        assert client.get(f"/v1/repos/{repo_a_id}/index-snapshot?sha=not-hex!", headers=headers).status_code == 400
        assert client.get(f"/v1/repos/{repo_a_id}/index-snapshot?encoding=lz4", headers=headers).status_code == 400
        assert client.get("/v1/repos?limit=0", headers=headers).status_code == 400
        assert client.get("/v1/repos?offset=-1", headers=headers).status_code == 400
        # Missing repo & repo without snapshots -> 404
        assert client.get("/v1/repos/9999/index-snapshot", headers=headers).status_code == 404
        assert client.get(f"/v1/repos/{repo_b_id}/index-snapshot", headers=headers).status_code == 404
        # Snapshot row exists in DB but object missing from FilesystemSnapshotStore -> clean 404
        assert client.get(f"/v1/repos/{repo_a_id}/index-snapshot", headers=headers).status_code == 404

    # StorageError during streaming -> 503
    class _BrokenSnapshotStore(FilesystemSnapshotStore):
        async def get_object_stream(self, key: str, *, chunk_size: int = 65536):  # type: ignore[override]
            from factory_core.storage import StorageError

            raise StorageError("disk io failure")
            yield b""  # pragma: no cover

    broken_app = build_api_index_app(
        store=store,
        snapshot_store=_BrokenSnapshotStore(tmp_path / "broken"),
        bootstrap_admin_token="admin-tok",
    )
    with TestClient(broken_app) as client:
        headers = {"Authorization": "Bearer admin-tok"}
        assert client.get(f"/v1/repos/{repo_a_id}/index-snapshot", headers=headers).status_code == 503
        # Wildcard If-None-Match * and non-matching comma list
        assert (
            client.get(
                f"/v1/repos/{repo_a_id}/index-snapshot",
                headers={**headers, "If-None-Match": " , * "},
            ).status_code
            == 304
        )
        assert (
            client.get(
                f"/v1/repos/{repo_a_id}/index-snapshot",
                headers={**headers, "If-None-Match": '"other-etag"'},
            ).status_code
            == 503
        )


def test_client_list_repos_pagination_total_and_zero_n_plus_one(tmp_path: Path) -> None:
    """GET /v1/repos returns true paginated total and batches latest-snapshot lookups without N+1 queries."""

    class _CountingStore(InMemoryApiIndexRepository):
        def __init__(self) -> None:
            super().__init__()
            self.single_latest_calls = 0
            self.batch_latest_calls = 0

        async def get_latest_snapshot(self, repo_id: int, *, branch: str | None = None):  # type: ignore[override]
            self.single_latest_calls += 1
            return await super().get_latest_snapshot(repo_id, branch=branch)

        async def get_branch_latest_snapshots_for_repos(self, repo_ids):  # type: ignore[override]
            self.batch_latest_calls += 1
            return await super().get_branch_latest_snapshots_for_repos(repo_ids)

    store = _CountingStore()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")

    async def _seed() -> tuple[list[int], str, str]:
        ids: list[int] = []
        digest = hashlib.sha256(b"db").hexdigest()
        for i in range(5):
            r = await store.create_repo(forge="github", slug=f"acme/repo-{i}", default_branch="main")
            ids.append(r.id)
            sha = f"{i + 1:040x}"
            await store.commit_snapshot(
                SnapshotCreate(
                    repo_id=r.id,
                    commit_sha=sha,
                    branch="main",
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    uncompressed_bytes=2,
                    zstd_object_key=snapshot_object_key(
                        repo_id=r.id,
                        commit_sha=sha,
                        schema_version="4",
                        embedding_schema_version="",
                        uncompressed_sha256=digest,
                        encoding="zstd",
                    ),
                    zstd_sha256=digest,
                    zstd_bytes=2,
                    gzip_object_key=snapshot_object_key(
                        repo_id=r.id,
                        commit_sha=sha,
                        schema_version="4",
                        embedding_schema_version="",
                        uncompressed_sha256=digest,
                        encoding="gzip",
                    ),
                    gzip_sha256=digest,
                    gzip_bytes=2,
                ),
                update_latest=True,
            )
        await store.create_repo(forge="github", slug="acme/disabled-repo", default_branch="main", enabled=False)

        all_plain, all_prefix, all_hash = generate_api_token("read")
        await store.create_api_token(
            name="all-reader",
            token_prefix=all_prefix,
            token_hash=all_hash,
            role="read",
            scope_mode="all_repos",
        )
        scoped_plain, scoped_prefix, scoped_hash = generate_api_token("read")
        await store.create_api_token(
            name="scoped-reader",
            token_prefix=scoped_prefix,
            token_hash=scoped_hash,
            role="read",
            scope_mode="selected_repos",
            repo_ids=ids[:3],
        )
        return ids, all_plain, scoped_plain

    _ids, all_plain, scoped_plain = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store)
    with TestClient(app) as client:
        page = client.get("/v1/repos?limit=2&offset=2", headers={"Authorization": f"Bearer {all_plain}"})
        assert page.status_code == 200
        body = page.json()
        assert body["total"] == 5
        assert body["limit"] == 2
        assert body["offset"] == 2
        assert len(body["items"]) == 2
        assert [item["slug"] for item in body["items"]] == ["acme/repo-2", "acme/repo-3"]
        assert all(item["latest_snapshot"] is not None for item in body["items"])

        scoped_page = client.get("/v1/repos?limit=2&offset=2", headers={"Authorization": f"Bearer {scoped_plain}"})
        assert scoped_page.status_code == 200
        scoped_body = scoped_page.json()
        assert scoped_body["total"] == 3
        assert len(scoped_body["items"]) == 1
        assert scoped_body["items"][0]["slug"] == "acme/repo-2"

    assert store.single_latest_calls == 0
    assert store.batch_latest_calls == 2


def test_multibranch_snapshot_lookup_and_default_fallback(tmp_path: Path) -> None:
    """GET /v1/repos/{id}/index-snapshot supports ?branch=, defaults omitted/blank to default_branch, and avoids cross-branch leak."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")

    async def _seed() -> tuple[int, int, str, str]:
        r_both = await store.create_repo(
            forge="github",
            slug="acme/multi",
            default_branch="main",
            tracked_branches=["main", "release/*"],
        )
        r_rel_only = await store.create_repo(
            forge="github",
            slug="acme/release-only",
            default_branch="main",
            tracked_branches=["main", "release/*"],
        )
        sha_main = "a" * 40
        sha_rel = "b" * 40
        for repo_id, branch, sha, payload in (
            (r_both.id, "main", sha_main, b"MAIN_ZST"),
            (r_both.id, "release/2.x", sha_rel, b"REL_ZST"),
            (r_rel_only.id, "release/3.x", sha_rel, b"REL3_ZST"),
        ):
            uncomp_sha = hashlib.sha256(payload).hexdigest()
            zkey = snapshot_object_key(
                repo_id=repo_id,
                commit_sha=sha,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=uncomp_sha,
                encoding="zstd",
            )
            gkey = snapshot_object_key(
                repo_id=repo_id,
                commit_sha=sha,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=uncomp_sha,
                encoding="gzip",
            )
            await fs_store.put_object_bytes(zkey, payload)
            await fs_store.put_object_bytes(gkey, payload)
            await store.commit_snapshot(
                SnapshotCreate(
                    repo_id=repo_id,
                    commit_sha=sha,
                    branch=branch,
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=uncomp_sha,
                    uncompressed_bytes=len(payload),
                    zstd_object_key=zkey,
                    zstd_sha256=uncomp_sha,
                    zstd_bytes=len(payload),
                    gzip_object_key=gkey,
                    gzip_sha256=uncomp_sha,
                    gzip_bytes=len(payload),
                ),
                update_latest=True,
            )
        return r_both.id, r_rel_only.id, sha_main, sha_rel

    both_id, rel_only_id, sha_main, sha_rel = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="admin-tok")
    headers = {"Authorization": "Bearer admin-tok"}
    with TestClient(app) as client:
        repos_resp = client.get("/v1/repos", headers=headers)
        assert repos_resp.status_code == 200
        by_id = {item["id"]: item for item in repos_resp.json()["items"]}
        assert by_id[both_id]["tracked_branches"] == ["main", "release/*"]
        assert by_id[both_id]["latest_snapshot"]["branch"] == "main"
        assert [s["branch"] for s in by_id[both_id]["branch_snapshots"]] == ["main", "release/2.x"]
        assert by_id[rel_only_id]["latest_snapshot"] is None
        assert [s["branch"] for s in by_id[rel_only_id]["branch_snapshots"]] == ["release/3.x"]

        # Omitted or blank ?branch= defaults strictly to default_branch ('main')
        for query in ("", "?sha=latest", "?sha=latest&branch=", "?sha=latest&branch=%20%20"):
            resp_main = client.get(f"/v1/repos/{both_id}/index-snapshot{query}", headers=headers)
            assert resp_main.status_code == 200
            assert resp_main.content == b"MAIN_ZST"
            assert resp_main.headers["x-eidos-branch"] == "main"
            assert resp_main.headers["x-eidos-commit-sha"] == sha_main

        # Explicit ?branch=release/2.x serves release branch snapshot
        resp_rel = client.get(
            f"/v1/repos/{both_id}/index-snapshot?sha=latest&branch=release/2.x",
            headers=headers,
        )
        assert resp_rel.status_code == 200
        assert resp_rel.content == b"REL_ZST"
        assert resp_rel.headers["x-eidos-branch"] == "release/2.x"
        assert resp_rel.headers["x-eidos-commit-sha"] == sha_rel

        # Never silently fall back to release/3.x when default_branch 'main' has no snapshot
        assert client.get(f"/v1/repos/{rel_only_id}/index-snapshot?sha=latest", headers=headers).status_code == 404
        assert (
            client.get(
                f"/v1/repos/{rel_only_id}/index-snapshot?sha=latest&branch=release/3.x",
                headers=headers,
            ).status_code
            == 200
        )

        # Invalid / non-ASCII branch params rejected with 400 (never 500 UnicodeEncodeError in X-Eidos-Branch)
        for bad_branch in ("bad..name", "release/%E6%97%A5%E6%9C%AC", "a/.hidden", "a.lock/b", "bad]name"):
            assert (
                client.get(f"/v1/repos/{both_id}/index-snapshot?branch={bad_branch}", headers=headers).status_code
                == 400
            )

        # Pinned SHA scoped to wrong branch returns 404; right branch returns 200
        assert (
            client.get(
                f"/v1/repos/{both_id}/index-snapshot?sha={sha_rel}&branch=main",
                headers=headers,
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/v1/repos/{both_id}/index-snapshot?sha={sha_rel}&branch=release/2.x",
                headers=headers,
            ).status_code
            == 200
        )

        # Pinned SHA with omitted branch prefers repo.default_branch on tie even when another branch was built later!
        shared_sha = "c" * 40
        for branch_name, payload in (("main", b"SHARED_MAIN_ZST"), ("release/2.x", b"SHARED_REL_ZST")):
            uncomp_sha = hashlib.sha256(payload).hexdigest()
            zkey = snapshot_object_key(
                repo_id=both_id,
                commit_sha=shared_sha,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=uncomp_sha,
                encoding="zstd",
            )
            gkey = snapshot_object_key(
                repo_id=both_id,
                commit_sha=shared_sha,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=uncomp_sha,
                encoding="gzip",
            )
            asyncio.run(fs_store.put_object_bytes(zkey, payload))
            asyncio.run(fs_store.put_object_bytes(gkey, payload))
            asyncio.run(
                store.commit_snapshot(
                    SnapshotCreate(
                        repo_id=both_id,
                        commit_sha=shared_sha,
                        branch=branch_name,
                        schema_version="4",
                        embedding_schema_version="",
                        uncompressed_sha256=uncomp_sha,
                        uncompressed_bytes=len(payload),
                        zstd_object_key=zkey,
                        zstd_sha256=uncomp_sha,
                        zstd_bytes=len(payload),
                        gzip_object_key=gkey,
                        gzip_sha256=uncomp_sha,
                        gzip_bytes=len(payload),
                    ),
                    update_latest=False,
                )
            )

        pinned_default = client.get(f"/v1/repos/{both_id}/index-snapshot?sha={shared_sha}", headers=headers)
        assert pinned_default.status_code == 200
        assert pinned_default.headers["x-eidos-branch"] == "main"
        assert pinned_default.content == b"SHARED_MAIN_ZST"

        # Explicit ?branch=release/2.x still selects the release snapshot for the shared SHA
        pinned_rel = client.get(
            f"/v1/repos/{both_id}/index-snapshot?sha={shared_sha}&branch=release/2.x",
            headers=headers,
        )
        assert pinned_rel.status_code == 200
        assert pinned_rel.headers["x-eidos-branch"] == "release/2.x"
        assert pinned_rel.content == b"SHARED_REL_ZST"
