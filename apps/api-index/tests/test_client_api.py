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
        avail = body["items"][0]["available_snapshots"]
        assert [snap["commit_sha"] for snap in avail] == [sha_latest, sha_old]
        assert [snap["has_embeddings"] for snap in avail] == [True, False]
        assert set(avail[0].keys()) == {
            "commit_sha",
            "schema_version",
            "embedding_schema_version",
            "has_embeddings",
            "built_at",
        }

        # All-repos read token sees enabled repos only (excludes disabled repo)
        resp_all = client.get("/v1/repos", headers={"Authorization": f"Bearer {all_plain}"})
        assert resp_all.status_code == 200
        all_items = resp_all.json()["items"]
        assert [item["slug"] for item in all_items] == ["acme/alpha", "acme/beta"]
        assert all_items[1]["available_snapshots"] == []

        # Scoped token forbidden (403) on repo_b AND on nonexistent repo (no existence oracle, no snapshot leak)
        forb_b = client.get(
            f"/v1/repos/{repo_b_id}/index-snapshot?sha={'f' * 40}",
            headers={"Authorization": f"Bearer {scoped_plain}"},
        )
        assert forb_b.status_code == 403
        assert "available_snapshots" not in forb_b.json()

        forb_missing = client.get(
            f"/v1/repos/99999/index-snapshot?sha={'f' * 40}",
            headers={"Authorization": f"Bearer {scoped_plain}"},
        )
        assert forb_missing.status_code == 403
        assert "available_snapshots" not in forb_missing.json()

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
        # Missing repo & disabled repo -> 404 without available_snapshots
        missing_repo_resp = client.get("/v1/repos/9999/index-snapshot", headers=headers)
        assert missing_repo_resp.status_code == 404
        assert "available_snapshots" not in missing_repo_resp.json()

        disabled_repo = asyncio.run(store.get_repo_by_forge_slug("github", "acme/disabled"))
        assert disabled_repo is not None
        disabled_repo_resp = client.get(f"/v1/repos/{disabled_repo.id}/index-snapshot", headers=headers)
        assert disabled_repo_resp.status_code == 404
        assert "available_snapshots" not in disabled_repo_resp.json()

        # Enabled repo without snapshots -> 404 with empty available_snapshots and Cache-Control: no-store
        empty_repo_resp = client.get(f"/v1/repos/{repo_b_id}/index-snapshot", headers=headers)
        assert empty_repo_resp.status_code == 404
        assert empty_repo_resp.headers["cache-control"] == "no-store"
        assert empty_repo_resp.json()["available_snapshots"] == []

        # Snapshot row exists in DB but object missing from FilesystemSnapshotStore -> clean 404 excluding missing row
        missing_obj_latest = client.get(f"/v1/repos/{repo_a_id}/index-snapshot", headers=headers)
        assert missing_obj_latest.status_code == 404
        assert missing_obj_latest.headers["cache-control"] == "no-store"
        assert [s["commit_sha"] for s in missing_obj_latest.json()["available_snapshots"]] == [_sha_old]

        missing_obj_old = client.get(f"/v1/repos/{repo_a_id}/index-snapshot?sha={_sha_old}", headers=headers)
        assert missing_obj_old.status_code == 404
        assert missing_obj_old.headers["cache-control"] == "no-store"
        assert [s["commit_sha"] for s in missing_obj_old.json()["available_snapshots"]] == [_sha_latest]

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
            self.single_list_calls = 0
            self.batch_list_calls = 0
            self.settings_calls = 0

        async def get_server_settings(self):  # type: ignore[override]
            self.settings_calls += 1
            return await super().get_server_settings()

        async def get_latest_snapshot(self, repo_id: int):  # type: ignore[override]
            self.single_latest_calls += 1
            return await super().get_latest_snapshot(repo_id)

        async def get_latest_snapshots_for_repos(self, repo_ids):  # type: ignore[override]
            self.batch_latest_calls += 1
            return await super().get_latest_snapshots_for_repos(repo_ids)

        async def list_snapshots(self, repo_id: int, *, limit: int = 50):  # type: ignore[override]
            self.single_list_calls += 1
            return await super().list_snapshots(repo_id, limit=limit)

        async def list_snapshots_for_repos(self, repo_ids, *, max_per_repo=None, default_limit=5):  # type: ignore[override]
            self.batch_list_calls += 1
            return await super().list_snapshots_for_repos(
                repo_ids, max_per_repo=max_per_repo, default_limit=default_limit
            )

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
        assert all(len(item["available_snapshots"]) == 1 for item in body["items"])

        scoped_page = client.get("/v1/repos?limit=2&offset=2", headers={"Authorization": f"Bearer {scoped_plain}"})
        assert scoped_page.status_code == 200
        scoped_body = scoped_page.json()
        assert scoped_body["total"] == 3
        assert len(scoped_body["items"]) == 1
        assert scoped_body["items"][0]["slug"] == "acme/repo-2"
        assert len(scoped_body["items"][0]["available_snapshots"]) == 1

        # Empty page short-circuits without querying settings or snapshot tables.
        empty_page = client.get("/v1/repos?limit=2&offset=100", headers={"Authorization": f"Bearer {all_plain}"})
        assert empty_page.status_code == 200
        assert empty_page.json() == {"items": [], "total": 5, "limit": 2, "offset": 100}

    assert store.single_latest_calls == 0
    assert store.batch_latest_calls == 2
    assert store.single_list_calls == 0
    assert store.batch_list_calls == 2
    assert store.settings_calls == 2
