"""End-to-end contract and reference client-selection tests for retained snapshot SHAs (Issue #2)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import fast_yaml
from fastapi.testclient import TestClient

from api_index import RetainedSnapshotSummary, build_api_index_app
from api_index.services.auth import generate_api_token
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


def _select_closest_snapshot_sha(
    available_snapshots: Sequence[dict[str, Any]],
    *,
    compatible_schema_version: str,
    merge_base: str | None,
    first_parent_history: Sequence[str] | None,
) -> str | None:
    """Reference implementation of docs/src/how-to/client-integration.md selection algorithm."""
    compatible = [snap for snap in available_snapshots if snap["schema_version"] == compatible_schema_version]
    if not compatible:
        return None

    by_sha = {snap["commit_sha"].lower(): snap["commit_sha"] for snap in compatible}

    # Shallow clone without known merge_base: fall back to newest compatible snapshot.
    if not merge_base:
        return compatible[0]["commit_sha"]

    # 1. Exact match on merge_base (applies even on shallow clones lacking first_parent_history).
    norm_merge_base = merge_base.lower()
    if norm_merge_base in by_sha:
        return by_sha[norm_merge_base]

    # Shallow clone / missing local history: fall back to newest compatible snapshot.
    if not first_parent_history:
        return compatible[0]["commit_sha"]

    # 2. Newest cached ancestor walking first-parent history from merge_base.
    for commit in first_parent_history:
        hit = by_sha.get(commit.lower())
        if hit is not None:
            return hit

    # 3. Stale branch older than every retained compatible snapshot: pick oldest compatible (server tail).
    return compatible[-1]["commit_sha"]


def _resolve_snapshot_with_api(
    client: TestClient,
    *,
    repo_id: int,
    token: str,
    compatible_schema_version: str,
    merge_base: str | None,
    first_parent_history: Sequence[str] | None,
) -> tuple[str | None, int | None, dict[str, str]]:
    """Exercise the real api-index client endpoints following the documented pull flow."""
    headers = {"Authorization": f"Bearer {token}"}

    # Shallow clone without merge_base starts directly at latest filtered by compatible schema_version.
    if not merge_base:
        resp = client.get(
            f"/v1/repos/{repo_id}/index-snapshot?sha=latest&schema_version={compatible_schema_version}&encoding=zstd",
            headers=headers,
        )
        if resp.status_code == 200:
            assert resp.headers.get("x-eidos-schema-version") == compatible_schema_version
            return resp.headers["x-eidos-commit-sha"], 200, dict(resp.headers)
        if resp.status_code == 404:
            assert resp.headers.get("cache-control") == "no-store"
            available = resp.json()["available_snapshots"]
            for item in available:
                RetainedSnapshotSummary.model_validate(item)
            chosen = _select_closest_snapshot_sha(
                available,
                compatible_schema_version=compatible_schema_version,
                merge_base=None,
                first_parent_history=None,
            )
            if chosen is None:
                return None, None, {}
            fb_resp = client.get(
                f"/v1/repos/{repo_id}/index-snapshot?sha={chosen}&schema_version={compatible_schema_version}&encoding=zstd",
                headers=headers,
            )
            return fb_resp.headers["x-eidos-commit-sha"], fb_resp.status_code, dict(fb_resp.headers)
        return None, resp.status_code, dict(resp.headers)

    # First request: exact merge-base SHA scoped to compatible schema_version.
    resp = client.get(
        f"/v1/repos/{repo_id}/index-snapshot?sha={merge_base}&schema_version={compatible_schema_version}&encoding=zstd",
        headers=headers,
    )
    if resp.status_code == 200:
        assert resp.headers.get("x-eidos-schema-version") == compatible_schema_version
        return resp.headers["x-eidos-commit-sha"], 200, dict(resp.headers)
    if resp.status_code == 404:
        assert resp.headers.get("cache-control") == "no-store"
        body = resp.json()
        available = body["available_snapshots"]
        for item in available:
            RetainedSnapshotSummary.model_validate(item)
    else:
        return None, resp.status_code, dict(resp.headers)

    chosen = _select_closest_snapshot_sha(
        available,
        compatible_schema_version=compatible_schema_version,
        merge_base=merge_base,
        first_parent_history=first_parent_history,
    )
    if chosen is None:
        return None, None, {}

    fb_resp = client.get(
        f"/v1/repos/{repo_id}/index-snapshot?sha={chosen}&schema_version={compatible_schema_version}&encoding=zstd",
        headers=headers,
    )
    assert fb_resp.status_code == 200
    assert fb_resp.headers.get("x-eidos-schema-version") == compatible_schema_version
    return fb_resp.headers["x-eidos-commit-sha"], fb_resp.status_code, dict(fb_resp.headers)


async def _add_snapshot(
    store: InMemoryApiIndexRepository,
    fs_store: FilesystemSnapshotStore,
    *,
    repo_id: int,
    commit_sha: str,
    schema_version: str = "4",
    embedding_schema_version: str = "harrier-v1",
    has_embeddings: bool = True,
    built_at: datetime,
    update_latest: bool = True,
) -> None:
    payload = f"snap-{commit_sha}-{schema_version}".encode()
    uncomp_sha = hashlib.sha256(payload).hexdigest()
    zstd_key = snapshot_object_key(
        repo_id=repo_id,
        commit_sha=commit_sha,
        schema_version=schema_version,
        embedding_schema_version=embedding_schema_version,
        uncompressed_sha256=uncomp_sha,
        encoding="zstd",
    )
    gzip_key = snapshot_object_key(
        repo_id=repo_id,
        commit_sha=commit_sha,
        schema_version=schema_version,
        embedding_schema_version=embedding_schema_version,
        uncompressed_sha256=uncomp_sha,
        encoding="gzip",
    )
    await fs_store.put_object_bytes(zstd_key, payload)
    await fs_store.put_object_bytes(gzip_key, payload)
    await store.commit_snapshot(
        SnapshotCreate(
            repo_id=repo_id,
            commit_sha=commit_sha,
            branch="main",
            schema_version=schema_version,
            embedding_schema_version=embedding_schema_version,
            uncompressed_sha256=uncomp_sha,
            uncompressed_bytes=len(payload),
            zstd_object_key=zstd_key,
            zstd_sha256=uncomp_sha,
            zstd_bytes=len(payload),
            gzip_object_key=gzip_key,
            gzip_sha256=uncomp_sha,
            gzip_bytes=len(payload),
            has_embeddings=has_embeddings,
            built_at=built_at,
        ),
        update_latest=update_latest,
    )


def test_closest_merge_base_resolution_all_cases(tmp_path: Path) -> None:
    """Verify exact hit, ahead-of-cache, coalesced commit, stale branch oldest, schema filter, and shallow clone."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    base_time = datetime(2027, 1, 1, 10, 0, 0, tzinfo=UTC)

    sha_a = "a" * 40
    sha_b = "b" * 40
    sha_c = "c" * 40
    sha_d1 = "d1" + "0" * 38
    sha_d = "d" * 40
    sha_e = "e" * 40
    sha_f = "f" * 40

    async def _seed() -> tuple[int, str]:
        repo = await store.create_repo(forge="github", slug="acme/main", default_branch="main", max_snapshots=5)
        await _add_snapshot(store, fs_store, repo_id=repo.id, commit_sha=sha_c, built_at=base_time)
        await _add_snapshot(
            store, fs_store, repo_id=repo.id, commit_sha=sha_d, built_at=base_time + timedelta(minutes=10)
        )
        await _add_snapshot(
            store, fs_store, repo_id=repo.id, commit_sha=sha_e, built_at=base_time + timedelta(minutes=20)
        )
        plain, prefix, thash = generate_api_token("read")
        await store.create_api_token(
            name="ci-reader",
            token_prefix=prefix,
            token_hash=thash,
            role="read",
            scope_mode="selected_repos",
            repo_ids=[repo.id],
        )
        return repo.id, plain

    repo_id, token = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store)

    with TestClient(app) as client:
        # 1. Exact hit (merge-base = D, mixed case normalized cleanly) -> immutable private 200
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=sha_d.upper(),
            first_parent_history=[sha_d, sha_c, sha_b, sha_a],
        )
        assert chosen == sha_d
        assert status == 200
        assert hdrs["cache-control"] == "private, max-age=31536000, immutable"
        assert "authorization" in hdrs["vary"].lower()

        # 2. Fresh branch ahead of cache (merge-base = F, building) -> 404 -> newest ancestor E
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=sha_f,
            first_parent_history=[sha_f, sha_e, sha_d, sha_c, sha_b, sha_a],
        )
        assert chosen == sha_e
        assert status == 200
        assert hdrs["cache-control"] == "private, max-age=31536000, immutable"
        assert "authorization" in hdrs["vary"].lower()

        # 3. Coalesced commit (merge-base = D1 between C and D) -> 404 -> newest cached ancestor C (NOT D!)
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=sha_d1,
            first_parent_history=[sha_d1, sha_c, sha_b, sha_a],
        )
        assert chosen == sha_c
        assert status == 200
        assert hdrs["cache-control"] == "private, max-age=31536000, immutable"
        assert "authorization" in hdrs["vary"].lower()

        # 4. Stale / long-lived branch (merge-base = B older than C) -> 404 -> oldest compatible C (NOT E!)
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=sha_b,
            first_parent_history=[sha_b, sha_a],
        )
        assert chosen == sha_c
        assert status == 200
        assert hdrs["cache-control"] == "private, max-age=31536000, immutable"
        assert "authorization" in hdrs["vary"].lower()

        # 5. Shallow --depth 1 clone (no local merge_base / history) -> falls back to latest (E)
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=None,
            first_parent_history=None,
        )
        assert chosen == sha_e
        assert status == 200
        assert hdrs["cache-control"] == "no-cache"

        # Shallow clone with merge_base matching a cached snapshot but empty first_parent_history -> exact match (C)!
        assert (
            _select_closest_snapshot_sha(
                [
                    {"commit_sha": sha_e, "schema_version": "4", "built_at": "2027-01-01T10:20:00+00:00"},
                    {"commit_sha": sha_c, "schema_version": "4", "built_at": "2027-01-01T10:00:00+00:00"},
                ],
                compatible_schema_version="4",
                merge_base=sha_c.upper(),
                first_parent_history=None,
            )
            == sha_c
        )

        # Equal built_at timestamps: oldest-entry fallback aligns with server tail compatible[-1]
        assert (
            _select_closest_snapshot_sha(
                [
                    {"commit_sha": sha_e, "schema_version": "4", "built_at": "2027-01-01T10:00:00+00:00"},
                    {"commit_sha": sha_d, "schema_version": "4", "built_at": "2027-01-01T10:00:00+00:00"},
                ],
                compatible_schema_version="4",
                merge_base=sha_b,
                first_parent_history=[sha_b, sha_a],
            )
            == sha_d
        )

        # Shallow clone with merge_base known (uncached) and empty first_parent_history -> newest compatible (E)
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=sha_b,
            first_parent_history=None,
        )
        assert chosen == sha_e
        assert status == 200
        assert hdrs["cache-control"] == "private, max-age=31536000, immutable"
        assert "authorization" in hdrs["vary"].lower()

        # 6. Zero compatible schema versions -> returns None (never pulls incompatible latest)
        chosen, status, _ = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="99",
            merge_base=sha_b,
            first_parent_history=[sha_b, sha_a],
        )
        assert chosen is None
        assert status is None


def test_schema_version_filtering_and_mismatch_fallback(tmp_path: Path) -> None:
    """Client filters available_snapshots by schema_version on exact-hit mismatch, stale branch, and shallow clone."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    base_time = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)

    sha_old_v3 = "1" * 40
    sha_c_v4 = "2" * 40
    sha_d_v4 = "3" * 40
    sha_e_v5 = "4" * 40
    sha_stale = "5" * 40

    async def _seed() -> tuple[int, str]:
        repo = await store.create_repo(forge="github", slug="acme/schema", default_branch="main", max_snapshots=5)
        await _add_snapshot(
            store, fs_store, repo_id=repo.id, commit_sha=sha_old_v3, schema_version="3", built_at=base_time
        )
        await _add_snapshot(
            store,
            fs_store,
            repo_id=repo.id,
            commit_sha=sha_c_v4,
            schema_version="4",
            built_at=base_time + timedelta(minutes=5),
        )
        await _add_snapshot(
            store,
            fs_store,
            repo_id=repo.id,
            commit_sha=sha_d_v4,
            schema_version="4",
            built_at=base_time + timedelta(minutes=10),
        )
        await _add_snapshot(
            store,
            fs_store,
            repo_id=repo.id,
            commit_sha=sha_e_v5,
            schema_version="5",
            built_at=base_time + timedelta(minutes=15),
        )
        plain, prefix, thash = generate_api_token("read")
        await store.create_api_token(
            name="v4-client",
            token_prefix=prefix,
            token_hash=thash,
            role="read",
            scope_mode="all_repos",
        )
        return repo.id, plain

    repo_id, token = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store)

    with TestClient(app) as client:
        # Exact hit on E (schema 5 only) when client requires schema 4 -> 404 -> falls back to D (schema 4)
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=sha_e_v5,
            first_parent_history=[sha_e_v5, sha_d_v4, sha_c_v4, sha_old_v3],
        )
        assert chosen == sha_d_v4
        assert status == 200
        assert hdrs["x-eidos-schema-version"] == "4"

        # Stale branch older than all retained snapshots -> picks oldest compatible v4 (C), skipping v3 and v5
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=sha_stale,
            first_parent_history=[sha_stale],
        )
        assert chosen == sha_c_v4
        assert status == 200
        assert hdrs["x-eidos-schema-version"] == "4"

        # Shallow clone with incompatible latest (v5) -> ?sha=latest&schema_version=4 resolves directly to D (v4)
        chosen, status, hdrs = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="4",
            merge_base=None,
            first_parent_history=None,
        )
        assert chosen == sha_d_v4
        assert status == 200
        assert hdrs["x-eidos-schema-version"] == "4"
        assert hdrs["cache-control"] == "no-cache"

        # Shallow clone when NO compatible schema exists -> returns None
        chosen, status, _ = _resolve_snapshot_with_api(
            client,
            repo_id=repo_id,
            token=token,
            compatible_schema_version="99",
            merge_base=None,
            first_parent_history=None,
        )
        assert chosen is None
        assert status is None


def test_available_snapshots_bounds_backfill_is_latest_and_openapi_schema(tmp_path: Path) -> None:
    """Verify max_snapshots / default_max_snapshots bounds, is_latest preservation under backfills, and OpenAPI parity."""
    store = InMemoryApiIndexRepository()
    fs_store = FilesystemSnapshotStore(tmp_path / "snaps")
    base_time = datetime(2027, 1, 1, 14, 0, 0, tzinfo=UTC)

    shas = [f"{i + 1:040x}" for i in range(4)]

    async def _seed() -> tuple[int, int]:
        await store.update_server_settings(default_max_snapshots=2)
        repo_override = await store.create_repo(forge="github", slug="acme/override", max_snapshots=3)
        repo_default = await store.create_repo(forge="github", slug="acme/default", max_snapshots=None)

        # repo_override has 4 snapshots with max_snapshots=3 -> returns newest 3 (shas[3], shas[2], shas[1])
        for idx, sha in enumerate(shas):
            await _add_snapshot(
                store,
                fs_store,
                repo_id=repo_override.id,
                commit_sha=sha,
                built_at=base_time + timedelta(minutes=idx),
                update_latest=True,
            )

        # repo_default has default_max_snapshots=2:
        # shas[0] is is_latest=True with OLDEST built_at, while shas[1] and shas[2] are newer backfills (update_latest=False).
        # The retained window MUST preserve is_latest (shas[0]) plus newest backfill (shas[2]), ordered newest -> oldest!
        await _add_snapshot(
            store,
            fs_store,
            repo_id=repo_default.id,
            commit_sha=shas[0],
            built_at=base_time,
            update_latest=True,
        )
        await _add_snapshot(
            store,
            fs_store,
            repo_id=repo_default.id,
            commit_sha=shas[1],
            built_at=base_time + timedelta(minutes=10),
            update_latest=False,
        )
        await _add_snapshot(
            store,
            fs_store,
            repo_id=repo_default.id,
            commit_sha=shas[2],
            built_at=base_time + timedelta(minutes=20),
            update_latest=False,
        )
        return repo_override.id, repo_default.id

    repo_override_id, repo_default_id = asyncio.run(_seed())
    app = build_api_index_app(store=store, snapshot_store=fs_store, bootstrap_admin_token="admin-tok")
    headers = {"Authorization": "Bearer admin-tok"}

    with TestClient(app) as client:
        repos_resp = client.get("/v1/repos", headers=headers)
        assert repos_resp.status_code == 200
        by_id = {item["repo_id"]: item for item in repos_resp.json()["items"]}

        override_avail = by_id[repo_override_id]["available_snapshots"]
        assert [s["commit_sha"] for s in override_avail] == [shas[3], shas[2], shas[1]]

        default_avail = by_id[repo_default_id]["available_snapshots"]
        assert [s["commit_sha"] for s in default_avail] == [shas[2], shas[0]]

        # Validate every returned summary against Pydantic RetainedSnapshotSummary schema
        for item in by_id.values():
            for snap in item["available_snapshots"]:
                RetainedSnapshotSummary.model_validate(snap)

        # Verify 404 body matches bounds & ordering and passes RetainedSnapshotSummary validation
        miss_resp = client.get(f"/v1/repos/{repo_default_id}/index-snapshot?sha={'9' * 40}", headers=headers)
        assert miss_resp.status_code == 404
        assert miss_resp.headers["cache-control"] == "no-store"
        miss_body = miss_resp.json()
        assert [s["commit_sha"] for s in miss_body["available_snapshots"]] == [shas[2], shas[0]]
        for snap in miss_body["available_snapshots"]:
            RetainedSnapshotSummary.model_validate(snap)

    # Verify OpenAPI 3.1 contract declares RetainedSnapshotSummary, SnapshotNotFoundResponse, available_snapshots, and schema_version
    openapi_path = Path(__file__).resolve().parents[1] / "openapi.yaml"
    raw_spec = fast_yaml.safe_load(openapi_path.read_text(encoding="utf-8"))
    assert isinstance(raw_spec, dict)
    spec = cast(dict[str, Any], raw_spec)
    assert spec["info"]["version"] == "1.3.0"
    schemas = spec["components"]["schemas"]
    assert set(schemas["RetainedSnapshotSummary"]["required"]) == {
        "commit_sha",
        "schema_version",
        "embedding_schema_version",
        "has_embeddings",
        "built_at",
    }
    assert "available_snapshots" in schemas["ClientRepoSummary"]["properties"]
    assert "available_snapshots" not in schemas["ClientRepoSummary"]["required"]
    assert "available_snapshots" in schemas["SnapshotNotFoundResponse"]["properties"]
    snap_get = spec["paths"]["/v1/repos/{repo_id}/index-snapshot"]["get"]
    param_names = {p["name"] for p in snap_get["parameters"]}
    assert {"repo_id", "sha", "encoding", "schema_version", "If-None-Match"}.issubset(param_names)
    snap_404 = snap_get["responses"]["404"]
    assert snap_404["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/SnapshotNotFoundResponse"
