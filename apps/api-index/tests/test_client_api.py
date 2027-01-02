"""Client API tests binding INV-API-SNAPSHOT-READ-ONLY-SCOPED."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from api_index import RetainedSnapshotSummary, build_api_index_app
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
        assert snap_resp.headers["x-eidos-branch"] == "main"
        assert snap_resp.headers["x-eidos-commit-sha"] == sha_latest
        assert snap_resp.headers["x-eidos-snapshot-encoding"] == "zstd"
        assert snap_resp.headers["x-eidos-snapshot-wire-sha256"] == hashlib.sha256(zstd_bytes).hexdigest()
        assert snap_resp.headers["x-eidos-schema-version"] == "4"
        assert snap_resp.headers["x-eidos-embedding-schema-version"] == "harrier-v1"
        assert snap_resp.headers["x-eidos-has-embeddings"] == "true"
        etag = snap_resp.headers["etag"]

        # 200 streaming download (pinned SHA, gzip) with private immutable Cache-Control + Vary: Authorization
        gzip_resp = client.get(
            f"/v1/repos/{repo_a_id}/index-snapshot?sha={sha_old}&encoding=gzip",
            headers={"Authorization": f"Bearer {scoped_plain}"},
        )
        assert gzip_resp.status_code == 200
        assert gzip_resp.content == gzip_bytes
        assert gzip_resp.headers["cache-control"] == "private, max-age=31536000, immutable"
        assert gzip_resp.headers["vary"] == "Authorization"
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

        # Snapshot-miss 404 for authorized enabled repo returns Cache-Control: no-store + available_snapshots
        miss_resp = client.get(
            f"/v1/repos/{repo_a_id}/index-snapshot?sha={'e' * 40}",
            headers={"Authorization": f"Bearer {scoped_plain}"},
        )
        assert miss_resp.status_code == 404
        assert miss_resp.headers["cache-control"] == "no-store"
        miss_avail = miss_resp.json()["available_snapshots"]
        assert [s["commit_sha"] for s in miss_avail] == [sha_latest, sha_old]
        for item in miss_avail:
            RetainedSnapshotSummary.model_validate(item)

        # Missing and disabled repos return 404 with Cache-Control: no-store and omit available_snapshots
        missing_repo_404 = client.get(
            "/v1/repos/99999/index-snapshot",
            headers={"Authorization": f"Bearer {all_plain}"},
        )
        assert missing_repo_404.status_code == 404
        assert missing_repo_404.headers["cache-control"] == "no-store"
        assert "available_snapshots" not in missing_repo_404.json()

        disabled_repo = asyncio.run(store.get_repo_by_forge_slug("github", "acme/disabled"))
        assert disabled_repo is not None
        disabled_repo_404 = client.get(
            f"/v1/repos/{disabled_repo.id}/index-snapshot",
            headers={"Authorization": f"Bearer {all_plain}"},
        )
        assert disabled_repo_404.status_code == 404
        assert disabled_repo_404.headers["cache-control"] == "no-store"
        assert "available_snapshots" not in disabled_repo_404.json()

        # max_snapshots bounds available_snapshots on both GET /v1/repos and snapshot-miss 404
        asyncio.run(store.update_repo(repo_a_id, max_snapshots=1))
        bounded_repos = client.get("/v1/repos", headers={"Authorization": f"Bearer {scoped_plain}"})
        assert bounded_repos.status_code == 200
        assert [s["commit_sha"] for s in bounded_repos.json()["items"][0]["available_snapshots"]] == [sha_latest]
        bounded_miss = client.get(
            f"/v1/repos/{repo_a_id}/index-snapshot?sha={'e' * 40}",
            headers={"Authorization": f"Bearer {scoped_plain}"},
        )
        assert bounded_miss.status_code == 404
        assert bounded_miss.headers["cache-control"] == "no-store"
        assert [s["commit_sha"] for s in bounded_miss.json()["available_snapshots"]] == [sha_latest]
        asyncio.run(store.update_repo(repo_a_id, clear_max_snapshots=True))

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

    # Multi-branch invariant assertions: untruncated branch_snapshots, ?branch= lookup + default fallback,
    # and 404 available_snapshots branch/schema_version filtering.
    _assert_branch_snapshots_untruncated_and_404_filters(tmp_path / "multibranch")


class _CountingClientStore(InMemoryApiIndexRepository):
    """Counting InMemoryApiIndexRepository subclass to assert query batching and settings caching."""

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

    async def get_latest_snapshot(
        self,
        repo_id: int,
        *,
        branch: str | None = None,
        schema_version: str | None = None,
    ):  # type: ignore[override]
        self.single_latest_calls += 1
        return await super().get_latest_snapshot(repo_id, branch=branch, schema_version=schema_version)

    async def get_latest_snapshots_for_repos(self, repo_ids):  # type: ignore[override]
        self.batch_latest_calls += 1
        return await super().get_latest_snapshots_for_repos(repo_ids)

    async def get_branch_latest_snapshots_for_repos(self, repo_ids):  # type: ignore[override]
        self.batch_latest_calls += 1
        return await super().get_branch_latest_snapshots_for_repos(repo_ids)

    async def list_snapshots(
        self,
        repo_id: int,
        *,
        branch: str | None = None,
        has_portal: bool | None = None,
        limit: int = 50,
    ):  # type: ignore[override]
        self.single_list_calls += 1
        return await super().list_snapshots(repo_id, branch=branch, has_portal=has_portal, limit=limit)

    async def list_snapshots_for_repos(
        self,
        repo_ids,
        *,
        max_per_repo=None,
        default_limit=5,
        exclude_snapshot_ids=None,
        branch=None,
        schema_version=None,
    ):  # type: ignore[override]
        self.batch_list_calls += 1
        return await super().list_snapshots_for_repos(
            repo_ids,
            max_per_repo=max_per_repo,
            default_limit=default_limit,
            exclude_snapshot_ids=exclude_snapshot_ids,
            branch=branch,
            schema_version=schema_version,
        )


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
        # Invalid schema_version query values (empty, whitespace, oversized, control chars) -> 400
        for bad_sv in ("", "%20%20", "a" * 65, "4%0a5", "4%00", "4%205"):
            bad_sv_resp = client.get(
                f"/v1/repos/{repo_a_id}/index-snapshot?schema_version={bad_sv}",
                headers=headers,
            )
            assert bad_sv_resp.status_code == 400, f"expected 400 for schema_version={bad_sv!r}"
        assert client.get("/v1/repos?limit=0", headers=headers).status_code == 400
        assert client.get("/v1/repos?offset=-1", headers=headers).status_code == 400
        # Missing repo & disabled repo -> 404 with Cache-Control: no-store and without available_snapshots
        missing_repo_resp = client.get("/v1/repos/9999/index-snapshot", headers=headers)
        assert missing_repo_resp.status_code == 404
        assert missing_repo_resp.headers["cache-control"] == "no-store"
        assert "available_snapshots" not in missing_repo_resp.json()

        disabled_repo = asyncio.run(store.get_repo_by_forge_slug("github", "acme/disabled"))
        assert disabled_repo is not None
        disabled_repo_resp = client.get(f"/v1/repos/{disabled_repo.id}/index-snapshot", headers=headers)
        assert disabled_repo_resp.status_code == 404
        assert disabled_repo_resp.headers["cache-control"] == "no-store"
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
        avail_latest = missing_obj_latest.json()["available_snapshots"]
        assert [s["commit_sha"] for s in avail_latest] == [_sha_old]
        for item in avail_latest:
            RetainedSnapshotSummary.model_validate(item)

        missing_obj_old = client.get(f"/v1/repos/{repo_a_id}/index-snapshot?sha={_sha_old}", headers=headers)
        assert missing_obj_old.status_code == 404
        assert missing_obj_old.headers["cache-control"] == "no-store"
        avail_old = missing_obj_old.json()["available_snapshots"]
        assert [s["commit_sha"] for s in avail_old] == [_sha_latest]
        for item in avail_old:
            RetainedSnapshotSummary.model_validate(item)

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
    """GET /v1/repos returns true paginated total and runs a single atomic list_snapshots_for_repos query per page."""
    store = _CountingClientStore()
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
        assert store.batch_list_calls == 1
        assert store.batch_latest_calls == 1

        scoped_page = client.get("/v1/repos?limit=2&offset=2", headers={"Authorization": f"Bearer {scoped_plain}"})
        assert scoped_page.status_code == 200
        scoped_body = scoped_page.json()
        assert scoped_body["total"] == 3
        assert len(scoped_body["items"]) == 1
        assert scoped_body["items"][0]["slug"] == "acme/repo-2"
        assert len(scoped_body["items"][0]["available_snapshots"]) == 1
        assert store.batch_list_calls == 2
        assert store.batch_latest_calls == 2

        # Empty page short-circuits without querying settings or snapshot tables.
        empty_page = client.get("/v1/repos?limit=2&offset=100", headers={"Authorization": f"Bearer {all_plain}"})
        assert empty_page.status_code == 200
        assert empty_page.json() == {"items": [], "total": 5, "limit": 2, "offset": 100}

    assert store.single_latest_calls == 0
    assert store.batch_latest_calls == 2
    assert store.single_list_calls == 0
    assert store.batch_list_calls == 2
    assert store.settings_calls == 2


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


def test_client_list_repos_all_overrides_skips_settings_query(tmp_path: Path) -> None:
    """When every repo on a GET /v1/repos page sets max_snapshots, get_server_settings is skipped."""
    store = _CountingClientStore()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    digest = hashlib.sha256(b"payload").hexdigest()

    async def _seed() -> str:
        for idx, limit in enumerate((2, 3)):
            repo = await store.create_repo(forge="github", slug=f"acme/ovr-{idx}", max_snapshots=limit)
            sha = f"{idx + 1:040x}"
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
        plain, prefix, thash = generate_api_token("read")
        await store.create_api_token(
            name="ovr-reader",
            token_prefix=prefix,
            token_hash=thash,
            role="read",
            scope_mode="all_repos",
        )
        return plain

    token = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store)
    with TestClient(app) as client:
        resp = client.get("/v1/repos", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert len(items) == 2
        assert all(item["latest_snapshot"] is not None for item in items)
        assert all(len(item["available_snapshots"]) == 1 for item in items)

    assert store.settings_calls == 0
    assert store.batch_latest_calls == 1
    assert store.batch_list_calls == 1


def test_disabled_repo_with_snapshots_and_selected_repos_token_omits_available_snapshots(tmp_path: Path) -> None:
    """A disabled repo with retained snapshots must never leak available_snapshots even to a selected_repos token."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    sha = "a" * 40
    digest = hashlib.sha256(b"disabled-snap").hexdigest()

    async def _seed() -> tuple[int, str]:
        repo = await store.create_repo(forge="github", slug="acme/disabled-with-snaps", enabled=False)
        zkey = snapshot_object_key(
            repo_id=repo.id,
            commit_sha=sha,
            schema_version="4",
            embedding_schema_version="",
            uncompressed_sha256=digest,
            encoding="zstd",
        )
        gkey = snapshot_object_key(
            repo_id=repo.id,
            commit_sha=sha,
            schema_version="4",
            embedding_schema_version="",
            uncompressed_sha256=digest,
            encoding="gzip",
        )
        await fs_store.put_object_bytes(zkey, b"disabled-snap")
        await fs_store.put_object_bytes(gkey, b"disabled-snap")
        await store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo.id,
                commit_sha=sha,
                branch="main",
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                uncompressed_bytes=13,
                zstd_object_key=zkey,
                zstd_sha256=digest,
                zstd_bytes=13,
                gzip_object_key=gkey,
                gzip_sha256=digest,
                gzip_bytes=13,
            ),
            update_latest=True,
        )
        plain, prefix, thash = generate_api_token("read")
        await store.create_api_token(
            name="disabled-repo-reader",
            token_prefix=prefix,
            token_hash=thash,
            role="read",
            scope_mode="selected_repos",
            repo_ids=[repo.id],
        )
        return repo.id, plain

    disabled_id, token = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {token}"}
        repos_resp = client.get("/v1/repos", headers=headers)
        assert repos_resp.status_code == 200
        assert repos_resp.json()["items"] == []
        assert repos_resp.json()["total"] == 0

        for query in ("sha=latest", f"sha={sha}", f"sha={'b' * 40}"):
            resp = client.get(f"/v1/repos/{disabled_id}/index-snapshot?{query}", headers=headers)
            assert resp.status_code == 404
            assert resp.headers["cache-control"] == "no-store"
            assert "available_snapshots" not in resp.json()


def test_missing_artifact_promotes_fallback_under_max_snapshots_one_without_double_settings_query(
    tmp_path: Path,
) -> None:
    """ObjectNotFoundError excludes missing row before ROW_NUMBER() so fallback #2 appears even at max_snapshots=1."""
    store = _CountingClientStore()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    base_time = datetime(2027, 1, 1, 15, 0, 0, tzinfo=UTC)
    sha_healthy = "1" * 40
    sha_missing = "2" * 40
    healthy_bytes = b"HEALTHY_FALLBACK_BYTES"
    healthy_digest = hashlib.sha256(healthy_bytes).hexdigest()
    missing_digest = hashlib.sha256(b"MISSING_BYTES").hexdigest()

    async def _seed() -> tuple[int, int, str]:
        await store.update_server_settings(default_max_snapshots=1)
        repo_default = await store.create_repo(forge="github", slug="acme/fallback-default", max_snapshots=None)
        repo_override = await store.create_repo(forge="github", slug="acme/fallback-override", max_snapshots=1)

        for repo in (repo_default, repo_override):
            h_zkey = snapshot_object_key(
                repo_id=repo.id,
                commit_sha=sha_healthy,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=healthy_digest,
                encoding="zstd",
            )
            h_gkey = snapshot_object_key(
                repo_id=repo.id,
                commit_sha=sha_healthy,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=healthy_digest,
                encoding="gzip",
            )
            await fs_store.put_object_bytes(h_zkey, healthy_bytes)
            await fs_store.put_object_bytes(h_gkey, healthy_bytes)
            await store.commit_snapshot(
                SnapshotCreate(
                    repo_id=repo.id,
                    commit_sha=sha_healthy,
                    branch="main",
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=healthy_digest,
                    uncompressed_bytes=len(healthy_bytes),
                    zstd_object_key=h_zkey,
                    zstd_sha256=healthy_digest,
                    zstd_bytes=len(healthy_bytes),
                    gzip_object_key=h_gkey,
                    gzip_sha256=healthy_digest,
                    gzip_bytes=len(healthy_bytes),
                    built_at=base_time,
                ),
                update_latest=True,
            )
            # Commit newer is_latest=True snapshot WITHOUT writing its object to fs_store!
            m_zkey = snapshot_object_key(
                repo_id=repo.id,
                commit_sha=sha_missing,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=missing_digest,
                encoding="zstd",
            )
            m_gkey = snapshot_object_key(
                repo_id=repo.id,
                commit_sha=sha_missing,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=missing_digest,
                encoding="gzip",
            )
            await store.commit_snapshot(
                SnapshotCreate(
                    repo_id=repo.id,
                    commit_sha=sha_missing,
                    branch="main",
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=missing_digest,
                    uncompressed_bytes=13,
                    zstd_object_key=m_zkey,
                    zstd_sha256=missing_digest,
                    zstd_bytes=13,
                    gzip_object_key=m_gkey,
                    gzip_sha256=missing_digest,
                    gzip_bytes=13,
                    built_at=base_time + timedelta(minutes=5),
                ),
                update_latest=True,
            )

        plain, prefix, thash = generate_api_token("read")
        await store.create_api_token(
            name="fallback-reader",
            token_prefix=prefix,
            token_hash=thash,
            role="read",
            scope_mode="all_repos",
        )
        return repo_default.id, repo_override.id, plain

    repo_default_id, repo_override_id, token = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Repo inheriting default_max_snapshots=1 -> healthy fallback #2 returned AND settings fetched only once!
        store.settings_calls = 0
        resp_def = client.get(f"/v1/repos/{repo_default_id}/index-snapshot?sha=latest", headers=headers)
        assert resp_def.status_code == 404
        assert resp_def.headers["cache-control"] == "no-store"
        avail_def = resp_def.json()["available_snapshots"]
        assert [s["commit_sha"] for s in avail_def] == [sha_healthy]
        RetainedSnapshotSummary.model_validate(avail_def[0])
        assert store.settings_calls == 1

        # 2. Repo with explicit max_snapshots=1 -> healthy fallback #2 returned and fetchable immediately!
        resp_ovr = client.get(f"/v1/repos/{repo_override_id}/index-snapshot?sha=latest", headers=headers)
        assert resp_ovr.status_code == 404
        assert resp_ovr.headers["cache-control"] == "no-store"
        avail_ovr = resp_ovr.json()["available_snapshots"]
        assert [s["commit_sha"] for s in avail_ovr] == [sha_healthy]
        RetainedSnapshotSummary.model_validate(avail_ovr[0])

        fb_ok = client.get(f"/v1/repos/{repo_override_id}/index-snapshot?sha={sha_healthy}", headers=headers)
        assert fb_ok.status_code == 200
        assert fb_ok.content == healthy_bytes


def test_multi_schema_same_commit_sha_disambiguation_and_deduplication(tmp_path: Path) -> None:
    """Multi-schema rows sharing commit_sha are deduplicated per (commit_sha, schema_version) and fetchable via ?schema_version=."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    base_time = datetime(2027, 1, 1, 16, 0, 0, tzinfo=UTC)
    shared_sha = "c" * 40

    v4_old_bytes = b"V4_NO_EMB_PAYLOAD"
    v4_new_bytes = b"V4_HARRIER_PAYLOAD"
    v5_bytes = b"V5_HARRIER_PAYLOAD"

    async def _seed() -> tuple[int, str, str, str]:
        repo = await store.create_repo(forge="github", slug="acme/multi-schema", max_snapshots=10)

        async def _commit(
            payload: bytes,
            *,
            schema_version: str,
            embedding_schema_version: str,
            has_embeddings: bool,
            built_at: datetime,
            update_latest: bool,
        ) -> str:
            digest = hashlib.sha256(payload).hexdigest()
            zkey = snapshot_object_key(
                repo_id=repo.id,
                commit_sha=shared_sha,
                schema_version=schema_version,
                embedding_schema_version=embedding_schema_version,
                uncompressed_sha256=digest,
                encoding="zstd",
            )
            gkey = snapshot_object_key(
                repo_id=repo.id,
                commit_sha=shared_sha,
                schema_version=schema_version,
                embedding_schema_version=embedding_schema_version,
                uncompressed_sha256=digest,
                encoding="gzip",
            )
            await fs_store.put_object_bytes(zkey, payload)
            await fs_store.put_object_bytes(gkey, payload)
            await store.commit_snapshot(
                SnapshotCreate(
                    repo_id=repo.id,
                    commit_sha=shared_sha,
                    branch="main",
                    schema_version=schema_version,
                    embedding_schema_version=embedding_schema_version,
                    uncompressed_sha256=digest,
                    uncompressed_bytes=len(payload),
                    zstd_object_key=zkey,
                    zstd_sha256=digest,
                    zstd_bytes=len(payload),
                    gzip_object_key=gkey,
                    gzip_sha256=digest,
                    gzip_bytes=len(payload),
                    has_embeddings=has_embeddings,
                    built_at=built_at,
                ),
                update_latest=update_latest,
            )
            return zkey

        await _commit(
            v4_old_bytes,
            schema_version="4",
            embedding_schema_version="",
            has_embeddings=False,
            built_at=base_time,
            update_latest=False,
        )
        v4_new_zkey = await _commit(
            v4_new_bytes,
            schema_version="4",
            embedding_schema_version="harrier-v1",
            has_embeddings=True,
            built_at=base_time + timedelta(minutes=5),
            update_latest=False,
        )
        v5_zkey = await _commit(
            v5_bytes,
            schema_version="5",
            embedding_schema_version="harrier-v1",
            has_embeddings=True,
            built_at=base_time + timedelta(minutes=10),
            update_latest=True,
        )
        plain, prefix, thash = generate_api_token("read")
        await store.create_api_token(
            name="multi-reader",
            token_prefix=prefix,
            token_hash=thash,
            role="read",
            scope_mode="all_repos",
        )
        return repo.id, plain, v4_new_zkey, v5_zkey

    repo_id, token, v4_new_zkey, v5_zkey = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {token}"}

        # GET /v1/repos deduplicates (shared_sha, "4") to the winning row and keeps both ("5") and ("4").
        repos_resp = client.get("/v1/repos", headers=headers)
        assert repos_resp.status_code == 200
        avail = repos_resp.json()["items"][0]["available_snapshots"]
        assert [(s["commit_sha"], s["schema_version"], s["embedding_schema_version"]) for s in avail] == [
            (shared_sha, "5", "harrier-v1"),
            (shared_sha, "4", "harrier-v1"),
        ]
        for item in avail:
            RetainedSnapshotSummary.model_validate(item)

        # Direct pinned fetches with explicit schema_version disambiguate cleanly.
        resp_v4 = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha={shared_sha}&schema_version=4",
            headers=headers,
        )
        assert resp_v4.status_code == 200
        assert resp_v4.content == v4_new_bytes
        assert resp_v4.headers["x-eidos-schema-version"] == "4"
        assert resp_v4.headers["x-eidos-embedding-schema-version"] == "harrier-v1"
        assert resp_v4.headers["cache-control"] == "private, max-age=31536000, immutable"
        assert resp_v4.headers["vary"] == "Authorization"

        resp_v5 = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha={shared_sha}&schema_version=5",
            headers=headers,
        )
        assert resp_v5.status_code == 200
        assert resp_v5.content == v5_bytes
        assert resp_v5.headers["x-eidos-schema-version"] == "5"

        # Omitting schema_version remains backward-compatible and returns the winning (v5 is_latest) row.
        resp_default = client.get(f"/v1/repos/{repo_id}/index-snapshot?sha={shared_sha}", headers=headers)
        assert resp_default.status_code == 200
        assert resp_default.content == v5_bytes
        assert resp_default.headers["x-eidos-schema-version"] == "5"

        # sha=latest with schema_version=4 selects newest v4 snapshot with Cache-Control: no-cache.
        resp_latest_v4 = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha=latest&schema_version=4",
            headers=headers,
        )
        assert resp_latest_v4.status_code == 200
        assert resp_latest_v4.content == v4_new_bytes
        assert resp_latest_v4.headers["x-eidos-schema-version"] == "4"
        assert resp_latest_v4.headers["cache-control"] == "no-cache"

        # Unknown schema_version returns 404 with available_snapshots filtered strictly to schema_version=99 (empty).
        resp_miss_sv = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha={shared_sha}&schema_version=99",
            headers=headers,
        )
        assert resp_miss_sv.status_code == 404
        assert resp_miss_sv.headers["cache-control"] == "no-store"
        assert resp_miss_sv.json()["available_snapshots"] == []

        # If v5 artifact disappears from storage, 404 excludes v5 row while keeping (shared_sha, "4") fetchable!
        asyncio.run(fs_store.delete_object(v5_zkey))
        resp_obj_miss = client.get(f"/v1/repos/{repo_id}/index-snapshot?sha={shared_sha}", headers=headers)
        assert resp_obj_miss.status_code == 404
        assert resp_obj_miss.headers["cache-control"] == "no-store"
        obj_miss_avail = resp_obj_miss.json()["available_snapshots"]
        assert [(s["commit_sha"], s["schema_version"]) for s in obj_miss_avail] == [(shared_sha, "4")]
        RetainedSnapshotSummary.model_validate(obj_miss_avail[0])

        resp_v4_after = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha={shared_sha}&schema_version=4",
            headers=headers,
        )
        assert resp_v4_after.status_code == 200
        assert resp_v4_after.content == v4_new_bytes

        # If winning v4 artifact also disappears, shadowed older v4 row AND incompatible v5 row are NOT advertised.
        asyncio.run(fs_store.delete_object(v4_new_zkey))
        resp_v4_missing = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha={shared_sha}&schema_version=4",
            headers=headers,
        )
        assert resp_v4_missing.status_code == 404
        assert resp_v4_missing.headers["cache-control"] == "no-store"
        assert resp_v4_missing.json()["available_snapshots"] == []


def _assert_branch_snapshots_untruncated_and_404_filters(tmp_path: Path) -> None:
    """Shared assertions for untruncated branch_snapshots, ?branch= resolution, and 404 branch/schema filtering."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    base_ts = datetime(2027, 1, 2, 10, 0, tzinfo=UTC)

    async def _seed() -> tuple[int, str, str]:
        repo = await store.create_repo(
            forge="github",
            slug="acme/many-branches",
            default_branch="main",
            tracked_branches=["main", "release/*"],
            max_snapshots=1,
        )
        branches = ["main", "release/1.x", "release/2.x", "release/3.x"]
        for idx, br in enumerate(branches):
            sha = f"{idx + 1:040x}"
            payload = f"snap-{br}".encode()
            digest = hashlib.sha256(payload).hexdigest()
            zkey = snapshot_object_key(
                repo_id=repo.id,
                commit_sha=sha,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                encoding="zstd",
            )
            gkey = snapshot_object_key(
                repo_id=repo.id,
                commit_sha=sha,
                schema_version="4",
                embedding_schema_version="",
                uncompressed_sha256=digest,
                encoding="gzip",
            )
            await fs_store.put_object_bytes(zkey, payload)
            await fs_store.put_object_bytes(gkey, payload)
            await store.commit_snapshot(
                SnapshotCreate(
                    repo_id=repo.id,
                    commit_sha=sha,
                    branch=br,
                    schema_version="4",
                    embedding_schema_version="",
                    uncompressed_sha256=digest,
                    uncompressed_bytes=len(payload),
                    zstd_object_key=zkey,
                    zstd_sha256=digest,
                    zstd_bytes=len(payload),
                    gzip_object_key=gkey,
                    gzip_sha256=digest,
                    gzip_bytes=len(payload),
                    built_at=base_ts + timedelta(minutes=idx),
                ),
                update_latest=True,
            )

        # Also add a newer schema_version="5" snapshot on release/2.x to verify schema_version filtering under max_snapshots=1
        sha_v5 = "5" * 40
        p5 = b"snap-rel2-v5"
        d5 = hashlib.sha256(p5).hexdigest()
        z5 = snapshot_object_key(
            repo_id=repo.id,
            commit_sha=sha_v5,
            schema_version="5",
            embedding_schema_version="",
            uncompressed_sha256=d5,
            encoding="zstd",
        )
        g5 = snapshot_object_key(
            repo_id=repo.id,
            commit_sha=sha_v5,
            schema_version="5",
            embedding_schema_version="",
            uncompressed_sha256=d5,
            encoding="gzip",
        )
        await fs_store.put_object_bytes(z5, p5)
        await fs_store.put_object_bytes(g5, p5)
        await store.commit_snapshot(
            SnapshotCreate(
                repo_id=repo.id,
                commit_sha=sha_v5,
                branch="release/2.x",
                schema_version="5",
                embedding_schema_version="",
                uncompressed_sha256=d5,
                uncompressed_bytes=len(p5),
                zstd_object_key=z5,
                zstd_sha256=d5,
                zstd_bytes=len(p5),
                gzip_object_key=g5,
                gzip_sha256=d5,
                gzip_bytes=len(p5),
                built_at=base_ts + timedelta(minutes=30),
            ),
            update_latest=True,
        )
        return repo.id, f"{3:040x}", sha_v5

    repo_id, sha_rel2_v4, sha_rel2_v5 = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="admin-tok")
    headers = {"Authorization": "Bearer admin-tok"}
    with TestClient(app) as client:
        # Even though max_snapshots=1, GET /v1/repos returns ALL 4 active branches in branch_snapshots!
        repos_body = client.get("/v1/repos", headers=headers).json()
        item = repos_body["items"][0]
        assert item["tracked_branches"] == ["main", "release/*"]
        assert item["latest_snapshot"]["branch"] == "main"
        assert [s["branch"] for s in item["branch_snapshots"]] == [
            "main",
            "release/1.x",
            "release/2.x",
            "release/3.x",
        ]
        assert len(item["available_snapshots"]) == 1

        # Omitted ?branch= defaults strictly to repo.default_branch; explicit ?branch= selects that branch
        default_resp = client.get(f"/v1/repos/{repo_id}/index-snapshot?sha=latest", headers=headers)
        assert default_resp.status_code == 200
        assert default_resp.headers["x-eidos-branch"] == "main"
        rel2_resp = client.get(f"/v1/repos/{repo_id}/index-snapshot?sha=latest&branch=release/2.x", headers=headers)
        assert rel2_resp.status_code == 200
        assert rel2_resp.headers["x-eidos-branch"] == "release/2.x"
        assert rel2_resp.headers["x-eidos-commit-sha"] == sha_rel2_v5

        # 404 with ?branch=release/2.x&schema_version=4 returns ONLY release/2.x schema_version=4 (not crowded out by v5 or other branches!)
        miss_rel2_v4 = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha={'9' * 40}&branch=release/2.x&schema_version=4",
            headers=headers,
        )
        assert miss_rel2_v4.status_code == 404
        assert [(s["commit_sha"], s["schema_version"]) for s in miss_rel2_v4.json()["available_snapshots"]] == [
            (sha_rel2_v4, "4")
        ]

        # 404 with ?branch=release/2.x (no schema_version) returns only release/2.x snapshots (newest v5), never main/release/1.x!
        miss_rel2 = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha={'9' * 40}&branch=release/2.x",
            headers=headers,
        )
        assert miss_rel2.status_code == 404
        assert [(s["commit_sha"], s["schema_version"]) for s in miss_rel2.json()["available_snapshots"]] == [
            (sha_rel2_v5, "5")
        ]

        # 404 with ?branch=nonexistent returns empty available_snapshots
        miss_unknown_br = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha=latest&branch=feature/missing",
            headers=headers,
        )
        assert miss_unknown_br.status_code == 404
        assert miss_unknown_br.json()["available_snapshots"] == []


def test_branch_snapshots_not_truncated_by_max_per_repo_and_404_filters_branch_and_schema(tmp_path: Path) -> None:
    """M2: GET /v1/repos returns all active branches' is_latest snapshots beyond max_snapshots, and 404 filters branch/schema_version."""
    _assert_branch_snapshots_untruncated_and_404_filters(tmp_path)
