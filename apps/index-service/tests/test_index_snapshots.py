"""Tests for multi-repo index snapshots, SHA-256 verification, retention, split-token auth, and direct webhooks."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import httpx
import orjson
import pytest
from compression import zstd

from index_service import (
    EmbeddingServer,
    FilesystemSnapshotStore,
    IndexServiceError,
    IndexSnapshotBuilder,
    ReadOnlyIndexService,
    RepoIndexConfig,
    build_index_http_app,
    default_clone_url_for_repo,
    load_repos_config_file,
    validate_clone_url,
    validate_env_var_ref,
)
from index_service.services.snapshots import _atomic_write_bytes, _validate_repo_id, _validate_sha_segment


def _init_git_repo(repo_dir: Path, *, initial_content: str = "v1") -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-b", "main", str(repo_dir)], check=True, capture_output=True, env=env)
    (repo_dir / "eidos").mkdir(exist_ok=True)
    (repo_dir / "eidos" / "system.md").write_text(f"# System {initial_content}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", f"commit {initial_content}"],
        check=True,
        capture_output=True,
        env=env,
    )
    return subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def _add_commit(repo_dir: Path, label: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    (repo_dir / "eidos" / "system.md").write_text(f"# System {label}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", f"commit {label}"], check=True, capture_output=True, env=env
    )
    return subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def _write_stub_eidos_cli(bin_path: Path) -> Path:
    """Create an executable stub `eidos` CLI that writes a real WAL-mode SQLite index.db and serves JSON queries."""
    script = f"""#!{sys.executable}
import os, pathlib, sqlite3, sys, orjson

args = sys.argv[1:]
cwd = pathlib.Path.cwd()
if args[:2] == ["index", "sync"]:
    cache = cwd / "eidos" / ".cache"
    cache.mkdir(parents=True, exist_ok=True)
    db = cache / "index.db"
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS entities (id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS spec_embeddings (entity_id TEXT PRIMARY KEY, embedding BLOB)")
    conn.execute("INSERT OR REPLACE INTO metadata VALUES ('schema_version', '2.0')")
    conn.execute("INSERT OR REPLACE INTO metadata VALUES ('embedding_schema_ver', 'harrier-v1')")
    content = (cwd / "eidos" / "system.md").read_text(encoding="utf-8").strip()
    conn.execute("INSERT OR REPLACE INTO entities VALUES ('SYS-TEST', ?)", (content,))
    conn.commit()
    conn.close()
    print(orjson.dumps({{"ok": True}}).decode())
    raise SystemExit(0)
if args[:3] == ["index", "semantic", "sync"]:
    db = cwd / "eidos" / ".cache" / "index.db"
    conn = sqlite3.connect(str(db))
    conn.execute("INSERT OR REPLACE INTO spec_embeddings VALUES ('SYS-TEST', ?)", (b"\\x00" * 16,))
    conn.commit()
    conn.close()
    print(orjson.dumps({{"ok": True, "embedded": 1}}).decode())
    raise SystemExit(0)
if args[:1] == ["context"]:
    print(orjson.dumps({{"cwd": str(cwd), "args": args}}).decode())
    raise SystemExit(0)
if args[:2] == ["index", "blast-radius"]:
    print(orjson.dumps({{"cwd": str(cwd), "target": args[-1]}}).decode())
    raise SystemExit(0)
sys.stderr.write("unexpected args: " + repr(args) + "\\n")
raise SystemExit(1)
"""
    bin_path.write_text(script, encoding="utf-8")
    os.chmod(bin_path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    return bin_path


def _gh_sig(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_snapshot_backup_digest_keying_and_retention(tmp_path: Path) -> None:
    """Verify INV-INDEX-SNAPSHOT-IMMUTABLE-AND-VERIFIED across backup export, digests, retention, webhooks, and persistence."""

    async def _run() -> None:
        repo_dir = tmp_path / "src-repo"
        sha1 = _init_git_repo(repo_dir, initial_content="v1")
        sha2 = _add_commit(repo_dir, "v2")
        sha3 = _add_commit(repo_dir, "v3")
        eidos_bin = _write_stub_eidos_cli(tmp_path / "fake-eidos")
        snap_dir = tmp_path / "snapshots"

        host_env = {
            "FACTORY_API_TOKEN": "admin-secret-tok",
            "INDEX_READ_TOKEN": "read-only-tok",
            "GH_HOOK_SECRET": "gh-push-secret",
            "GL_HOOK_SECRET": "gl-push-secret",
        }
        builder = IndexSnapshotBuilder(
            snapshot_dir=snap_dir,
            eidos_binary=str(eidos_bin),
            enable_embeddings=True,
            model_dir=tmp_path / "models",
            max_snapshots=2,
            max_worktrees_per_repo=2,
            host_env=host_env,
            repos=[
                RepoIndexConfig(
                    repo_id=7,
                    slug="acme/platform",
                    forge="github",
                    default_branch="main",
                    local_path=str(repo_dir),
                    webhook_secret_env="GH_HOOK_SECRET",
                ),
                RepoIndexConfig(
                    repo_id=8,
                    slug="acme/sub/service",
                    forge="gitlab",
                    default_branch="main",
                    local_path=str(repo_dir),
                    webhook_secret_env="GL_HOOK_SECRET",
                ),
            ],
            load_persisted_config=False,
        )

        # 1. Build 3 commits with max_snapshots=2 -> retention keeps newest 2, evicting sha1
        m1 = builder.build_snapshot_sync(7, sha=sha1)
        m2 = builder.build_snapshot_sync(7, sha=sha2)
        m3 = builder.build_snapshot_sync(7, sha=sha3)
        assert m1.commit_sha == sha1 and m2.commit_sha == sha2 and m3.commit_sha == sha3
        assert m3.schema_version == "2.0" and m3.embedding_schema_version == "harrier-v1"
        assert m3.has_embeddings is True
        retained_shas = [m.commit_sha for m in builder.store.list_manifests(7)]
        assert len(retained_shas) == 2
        assert sha3 in retained_shas and sha2 in retained_shas and sha1 not in retained_shas

        # Keying layout includes (repo_id, commit_sha, schema_version, embedding_schema_version) + content-addressed files
        key_dir = snap_dir / "repos" / "7" / "snapshots" / sha3 / "2.0__harrier-v1"
        digest_prefix = m3.uncompressed_sha256[:16]
        assert (key_dir / f"index.{digest_prefix}.db.zst").is_file()
        assert (key_dir / f"index.{digest_prefix}.db.gz").is_file()
        assert (key_dir / "manifest.json").is_file()

        # 2. HTTP download verifies zstd & gzip wire SHA-256, uncompressed SHA-256, SQLite backup cleanliness, and 304 ETag
        service = ReadOnlyIndexService(snapshot_builder=builder, eidos_binary=str(eidos_bin))
        app = build_index_http_app(service, snapshot_builder=builder, host_env=host_env)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            read_hdr = {"Authorization": "Bearer read-only-tok"}
            admin_hdr = {"Authorization": "Bearer admin-secret-tok"}

            repos_res = await client.get("/v1/repos", headers=read_hdr)
            assert repos_res.status_code == 200
            items = repos_res.json()["items"]
            repo7 = next(i for i in items if i["repo_id"] == 7)
            assert repo7["slug"] == "acme/platform"
            assert repo7["latest_sha"] == sha3
            assert repo7["has_embeddings"] is True

            zst_res = await client.get("/v1/repos/7/index-snapshot?sha=latest&encoding=zstd", headers=read_hdr)
            assert zst_res.status_code == 200
            assert zst_res.headers["x-eidos-commit-sha"] == sha3
            assert zst_res.headers["x-eidos-snapshot-encoding"] == "zstd"
            assert hashlib.sha256(zst_res.content).hexdigest() == zst_res.headers["x-eidos-snapshot-wire-sha256"]
            raw_zst = zstd.decompress(zst_res.content)
            assert hashlib.sha256(raw_zst).hexdigest() == zst_res.headers["x-eidos-snapshot-sha256"]
            assert raw_zst[:16] == b"SQLite format 3\x00"

            # Verify unpacked DB is a clean standalone SQLite DB via backup() containing v3 entity
            unpacked = tmp_path / "verify.db"
            unpacked.write_bytes(raw_zst)
            conn = sqlite3.connect(str(unpacked))
            assert conn.execute("PRAGMA quick_check;").fetchone()[0] == "ok"
            assert conn.execute("SELECT title FROM entities WHERE id='SYS-TEST';").fetchone()[0] == "# System v3"
            conn.close()

            # Conditional 304 Not Modified on matching ETag
            not_mod = await client.get(
                "/v1/repos/7/index-snapshot?sha=latest&encoding=zstd",
                headers={**read_hdr, "If-None-Match": zst_res.headers["etag"]},
            )
            assert not_mod.status_code == 304

            # Gzip encoding produces identical uncompressed SHA-256
            gz_res = await client.get(f"/v1/repos/7/index-snapshot?sha={sha2}&encoding=gzip", headers=read_hdr)
            assert gz_res.status_code == 200
            assert gz_res.headers["x-eidos-snapshot-encoding"] == "gzip"
            assert hashlib.sha256(gz_res.content).hexdigest() == gz_res.headers["x-eidos-snapshot-wire-sha256"]
            raw_gz = gzip.decompress(gz_res.content)
            assert (
                hashlib.sha256(raw_gz).hexdigest()
                == gz_res.headers["x-eidos-snapshot-sha256"]
                == m2.uncompressed_sha256
            )

            # Multi-repo worktree routing on /v1/context and 404 on evicted SHA
            ctx_ok = await client.post(
                "/v1/context", headers=read_hdr, json={"repo_id": 7, "sha": sha3, "component": "SYS-TEST"}
            )
            assert ctx_ok.status_code == 200
            assert sha3 in ctx_ok.json()["cwd"]
            ctx_evicted = await client.post(
                "/v1/context", headers=read_hdr, json={"repo_id": 7, "sha": sha1, "component": "SYS-TEST"}
            )
            assert ctx_evicted.status_code == 404

            # 3. Direct GitHub & GitLab push webhooks trigger default-branch rebuilds and ignore tags/non-default/deletions
            sha4 = _add_commit(repo_dir, "v4")
            gh_body = orjson.dumps(
                {"ref": "refs/heads/main", "after": sha4, "repository": {"full_name": "acme/platform"}}
            )
            gh_bad_sig = await client.post(
                "/webhooks/github",
                headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=deadbeef"},
                content=gh_body,
            )
            assert gh_bad_sig.status_code == 401
            gh_ok = await client.post(
                "/webhooks/github",
                headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _gh_sig("gh-push-secret", gh_body)},
                content=gh_body,
            )
            assert gh_ok.status_code == 202 and gh_ok.json()["commit_sha"] == sha4

            gh_feat = orjson.dumps(
                {"ref": "refs/heads/feature", "after": sha4, "repository": {"full_name": "acme/platform"}}
            )
            gh_feat_res = await client.post(
                "/webhooks/github",
                headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _gh_sig("gh-push-secret", gh_feat)},
                content=gh_feat,
            )
            assert gh_feat_res.status_code == 200 and gh_feat_res.json()["reason"] == "non_default_branch"

            gl_body = orjson.dumps(
                {
                    "object_kind": "push",
                    "ref": "refs/heads/main",
                    "after": sha4,
                    "project": {"path_with_namespace": "acme/sub/service"},
                }
            )
            gl_ok = await client.post(
                "/webhooks/gitlab",
                headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-push-secret"},
                content=gl_body,
            )
            assert gl_ok.status_code == 202 and gl_ok.json()["repo_id"] == 8

            # Wait briefly for queued background rebuild tasks to settle
            await asyncio.sleep(0.3)
            await builder.aclose()

            # 4. PUT /v1/admin/config persists sanitized env-var-only config to admin_config.json (0o600) across restarts
            put_res = await client.put(
                "/v1/admin/config",
                headers=admin_hdr,
                json={
                    "enable_embeddings": False,
                    "history_depth": 250,
                    "max_snapshots": 3,
                    "poll_interval_seconds": 0,
                    "repos": [
                        {
                            "repo_id": 9,
                            "slug": "acme/persisted",
                            "forge": "github",
                            "default_branch": "main",
                            "token_env": "ACME_GIT_TOKEN",
                            "webhook_secret_env": "ACME_HOOK_SECRET",
                        }
                    ],
                },
            )
            assert put_res.status_code == 200
            cfg_file = snap_dir / "admin_config.json"
            assert cfg_file.is_file()
            assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600

            reloaded = IndexSnapshotBuilder(snapshot_dir=snap_dir, load_persisted_config=True)
            assert reloaded.history_depth == 250
            assert reloaded.max_snapshots == 3
            assert reloaded.enable_embeddings is False
            reloaded_repo9 = reloaded.get_repo(9)
            assert reloaded_repo9 is not None
            assert reloaded_repo9.slug == "acme/persisted"

    asyncio.run(_run())


def test_snapshot_endpoints_reject_uploads_traversal_and_read_token_rebuild(tmp_path: Path) -> None:
    """Verify INV-INDEX-SNAPSHOT-NO-WORKER-WRITEBACK: read-only snapshots, split token 403/401, and traversal guards."""

    async def _run() -> None:
        host_env = {
            "FACTORY_API_TOKEN": "control-plane-admin-token",
            "INDEX_READ_TOKEN": "worker-read-only-token",
        }
        store = FilesystemSnapshotStore(tmp_path / "snaps")
        builder = IndexSnapshotBuilder(
            snapshot_dir=tmp_path / "snaps",
            store=store,
            host_env=host_env,
            repos=[RepoIndexConfig(repo_id=1, slug="acme/app", forge="github")],
            load_persisted_config=False,
        )
        app = build_index_http_app(snapshot_builder=builder, host_env=host_env)
        read_hdr = {"Authorization": "Bearer worker-read-only-token"}
        admin_hdr = {"Authorization": "Bearer control-plane-admin-token"}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Unauthenticated requests fail closed with 401
            assert (await client.get("/v1/repos")).status_code == 401
            assert (await client.get("/v1/repos/1/index-snapshot")).status_code == 401
            assert (await client.post("/v1/repos/1/index-snapshot/rebuild", json={})).status_code == 401
            assert (await client.get("/v1/admin/config")).status_code == 401
            assert (await client.put("/v1/admin/config", json={})).status_code == 401

            # Zero writeback/upload mutation methods exist on snapshot resource (405 Method Not Allowed)
            for method in ("PUT", "POST", "PATCH", "DELETE"):
                res = await client.request(method, "/v1/repos/1/index-snapshot", headers=admin_hdr, content=b"evil")
                assert res.status_code == 405, f"Expected 405 for {method}, got {res.status_code}"

            # INDEX_READ_TOKEN is explicitly rejected with 403 on rebuild and admin config endpoints
            assert (
                await client.post("/v1/repos/1/index-snapshot/rebuild", headers=read_hdr, json={})
            ).status_code == 403
            assert (await client.get("/v1/admin/config", headers=read_hdr)).status_code == 403
            assert (await client.put("/v1/admin/config", headers=read_hdr, json={})).status_code == 403

            # INDEX_READ_TOKEN is allowed on read endpoints (200 on /v1/repos, 404 when no snapshot built yet)
            assert (await client.get("/v1/repos", headers=read_hdr)).status_code == 200
            assert (await client.get("/v1/repos/1/index-snapshot", headers=read_hdr)).status_code == 404

            # Unsafe repo_id, path traversal, invalid sha, invalid encoding, and raw secrets in admin config rejected 400
            assert (await client.get("/v1/repos/0/index-snapshot", headers=read_hdr)).status_code == 400
            assert (await client.get("/v1/repos/abc/index-snapshot", headers=read_hdr)).status_code == 400
            assert (
                await client.get("/v1/repos/1/index-snapshot?sha=../../etc/passwd", headers=read_hdr)
            ).status_code == 400
            assert (await client.get("/v1/repos/1/index-snapshot?encoding=brotli", headers=read_hdr)).status_code == 400

            bad_secret = await client.put(
                "/v1/admin/config",
                headers=admin_hdr,
                json={
                    "repos": [
                        {
                            "repo_id": 1,
                            "slug": "acme/app",
                            "forge": "github",
                            "token_env": "ghp_rawSecretTokenNotEnvVar!",
                        }
                    ]
                },
            )
            assert bad_secret.status_code == 400

    asyncio.run(_run())


def test_snapshot_config_helpers_and_store_edge_cases(tmp_path: Path) -> None:
    """Verify URL/env/config validators, YAML/JSON config loading, and FilesystemSnapshotStore edge cases."""
    assert validate_env_var_ref(None, label="token_env") is None
    assert validate_env_var_ref("   ", label="token_env") is None
    assert validate_env_var_ref("MY_GIT_TOKEN_1", label="token_env") == "MY_GIT_TOKEN_1"
    with pytest.raises(ValueError, match="Invalid token_env"):
        validate_env_var_ref("123-bad", label="token_env")

    assert validate_clone_url("https://github.com/acme/app.git", forge="github") == "https://github.com/acme/app.git"
    assert validate_clone_url("file:///srv/repos/app.git", forge="bare_git") == "file:///srv/repos/app.git"
    assert validate_clone_url("/srv/repos/app.git", forge="bare_git") == "/srv/repos/app.git"
    for bad_url, forge in (
        ("", "github"),
        ("https://github.com/acme\n/app.git", "github"),
        ("-flag", "bare_git"),
        ("https://user:pass@github.com/acme/app.git", "github"),
        ("https:///no-hostname", "github"),
        ("http://169.254.169.254/latest/meta-data", "github"),
        ("https://[fd00:ec2::254]/latest", "github"),
        ("http://127.0.0.1/acme/app.git", "github"),
        ("https://10.0.0.5/acme/app.git", "github"),
        ("https://ghe.acme.internal/acme/app.git", "github"),
        ("http://github.com/acme/app.git", "github"),
        ("file:///srv/repos/app.git", "github"),
        ("file:///srv/repos/app.git?foo=1", "bare_git"),
        ("ext::sh -c id", "bare_git"),
        ("ssh://git@github.com/acme/app.git", "github"),
        ("/local/path", "github"),
    ):
        with pytest.raises(ValueError):
            validate_clone_url(bad_url, forge=forge)

    assert default_clone_url_for_repo("github", "") is None
    assert default_clone_url_for_repo("github", "noslash") is None
    assert default_clone_url_for_repo("github", "acme/app") == "https://github.com/acme/app.git"
    assert (
        default_clone_url_for_repo("github", "acme/app", api_base_url="https://api.github.com")
        == "https://github.com/acme/app.git"
    )
    assert (
        default_clone_url_for_repo("github", "acme/app", api_base_url="https://ghe.example.com/api/v3")
        == "https://ghe.example.com/acme/app.git"
    )
    assert default_clone_url_for_repo("gitlab", "acme/sub/app") == "https://gitlab.com/acme/sub/app.git"
    assert (
        default_clone_url_for_repo("gitlab", "acme/sub/app", api_base_url="https://git.example.com/api/v4")
        == "https://git.example.com/acme/sub/app.git"
    )
    assert default_clone_url_for_repo("bare_git", "acme/app") is None
    with pytest.raises(ValueError):
        default_clone_url_for_repo("github", "acme/app", api_base_url="https://user:secret@ghe.example.com/api/v3")

    with pytest.raises(ValueError, match="repo_id"):
        RepoIndexConfig(repo_id=0, slug="acme/app")
    with pytest.raises(ValueError, match="slug"):
        RepoIndexConfig(repo_id=1, slug="acme/../evil")
    with pytest.raises(ValueError, match="Unsupported forge"):
        RepoIndexConfig(repo_id=1, slug="acme/app", forge=cast(Any, "svn"))
    with pytest.raises(ValueError, match="default_branch"):
        RepoIndexConfig(repo_id=1, slug="acme/app", default_branch="-bad")
    with pytest.raises(ValueError, match="default_branch"):
        RepoIndexConfig(repo_id=1, slug="acme/app", default_branch="main..other")
    with pytest.raises(ValueError, match="local_path"):
        RepoIndexConfig(repo_id=1, slug="acme/app", local_path="-bad")
    with pytest.raises(ValueError, match="local_path"):
        RepoIndexConfig(repo_id=1, slug="acme/app", local_path="ext::sh -c id")
    with pytest.raises(ValueError):
        RepoIndexConfig(repo_id=1, slug="acme/app", api_base_url="https://user:secret@ghe.example.com/api/v3")
    with pytest.raises(ValueError):
        RepoIndexConfig(repo_id=1, slug="acme/app", api_base_url="http://169.254.169.254/latest")
    with pytest.raises(ValueError, match="history_depth"):
        RepoIndexConfig(repo_id=1, slug="acme/app", history_depth=0)
    with pytest.raises(ValueError, match="max_snapshots"):
        RepoIndexConfig(repo_id=1, slug="acme/app", max_snapshots=101)
    with pytest.raises(ValueError, match="repo_id"):
        RepoIndexConfig.from_mapping({"repo_id": True, "slug": "acme/app"})

    cfg_url = RepoIndexConfig(
        repo_id=1,
        slug="acme/app",
        forge="github",
        clone_url="https://github.com/acme/custom.git",
    )
    assert cfg_url.resolved_clone_source() == "https://github.com/acme/custom.git"
    cfg_blank = RepoIndexConfig(repo_id=2, slug="acme/app", forge="github", clone_url="   ")
    assert cfg_blank.clone_url is None
    assert cfg_blank.resolved_clone_source() == "https://github.com/acme/app.git"

    yaml_cfg = tmp_path / "repos.yaml"
    yaml_cfg.write_text(
        "enable_embeddings: true\nhistory_depth: 100\nmax_snapshots: 4\npoll_interval_seconds: 30\n"
        "repos:\n  - repo_id: 1\n    slug: acme/one\n    forge: github\n",
        encoding="utf-8",
    )
    g_yaml, r_yaml = load_repos_config_file(yaml_cfg)
    assert g_yaml == {"enable_embeddings": True, "history_depth": 100, "max_snapshots": 4, "poll_interval_seconds": 30}
    assert len(r_yaml) == 1 and r_yaml[0].slug == "acme/one"

    json_cfg = tmp_path / "repos.json"
    json_cfg.write_bytes(orjson.dumps({"repos": [{"id": 2, "slug": "acme/two", "forge": "gitlab"}]}))
    g_json, r_json = load_repos_config_file(json_cfg)
    assert g_json == {} and len(r_json) == 1 and r_json[0].repo_id == 2

    bad_root = tmp_path / "bad_root.json"
    bad_root.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping object"):
        load_repos_config_file(bad_root)

    bad_repos = tmp_path / "bad_repos.json"
    bad_repos.write_text('{"repos": "not-a-list"}', encoding="utf-8")
    with pytest.raises(ValueError, match="must be a list"):
        load_repos_config_file(bad_repos)

    with pytest.raises(ValueError, match="history_depth"):
        IndexSnapshotBuilder(snapshot_dir=tmp_path / "b", load_persisted_config=False, history_depth=0)
    with pytest.raises(ValueError, match="max_snapshots"):
        IndexSnapshotBuilder(snapshot_dir=tmp_path / "b", load_persisted_config=False, max_snapshots=0)
    with pytest.raises(ValueError, match="max_worktrees_per_repo"):
        IndexSnapshotBuilder(snapshot_dir=tmp_path / "b", load_persisted_config=False, max_worktrees_per_repo=0)
    with pytest.raises(ValueError, match="max_rebuild_queue"):
        IndexSnapshotBuilder(snapshot_dir=tmp_path / "b", load_persisted_config=False, max_rebuild_queue=0)
    with pytest.raises(ValueError, match="poll_interval_seconds"):
        IndexSnapshotBuilder(snapshot_dir=tmp_path / "b", load_persisted_config=False, poll_interval_seconds=-1)

    # FilesystemSnapshotStore edge cases: validation, atomic cleanup, corrupt manifests, and pruning
    with pytest.raises(IndexServiceError):
        _validate_sha_segment("not-a-sha")
    with pytest.raises(IndexServiceError):
        _validate_repo_id(0)

    target_dir = tmp_path / "is_a_dir"
    target_dir.mkdir()
    with pytest.raises(OSError):
        _atomic_write_bytes(target_dir, b"hello")

    store = FilesystemSnapshotStore(tmp_path / "store")
    with pytest.raises(IndexServiceError):
        store.get_snapshot(1, "latest", encoding=cast(Any, "brotli"))
    assert store.get_snapshot(1, "abcdef1") is None
    store._prune_old_snapshots(99, keep=1)

    sample_db = tmp_path / "sample.db"
    sample_db.write_bytes(b"SQLite format 3\x00" + b"\x00" * 64)
    m = store.publish_snapshot(
        repo_id=1,
        commit_sha="a" * 40,
        schema_version="2.0/beta!",
        embedding_schema_version="",
        uncompressed_db_path=sample_db,
        has_embeddings=False,
        max_snapshots=2,
    )
    assert store.get_snapshot(1, "0000000") is None
    pinned = store._snapshot_key_dir(1, m.commit_sha, m.schema_version, m.embedding_schema_version)
    corrupt_dir = store._snapshots_root(1) / ("b" * 40) / "v0__none"
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    (corrupt_dir / "manifest.json").write_text("{bad-json", encoding="utf-8")
    assert len(store.list_manifests(1)) == 1
    store._prune_old_snapshots(1, keep=0, pinned_dir=pinned)
    assert pinned.is_dir()

    latest_path = store._latest_path(1)
    latest_path.write_text("{corrupt", encoding="utf-8")
    assert store.get_latest_manifest(1) is None
    latest_path.write_text("[]", encoding="utf-8")
    assert store.get_latest_manifest(1) is None
    latest_path.write_text("{}", encoding="utf-8")
    assert store.get_latest_manifest(1) is None


def test_snapshot_builder_admin_config_worktrees_git_and_poller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify admin_config reload/validation, worktree fallbacks, git askpass/errors, rebuild dedup/429, and poller."""
    # 1. Corrupt / non-mapping / partial admin_config.json reload resilience
    bad_json_dir = tmp_path / "snap-bad-json"
    bad_json_dir.mkdir()
    (bad_json_dir / "admin_config.json").write_text("{not-json", encoding="utf-8")
    b_corrupt = IndexSnapshotBuilder(snapshot_dir=bad_json_dir, load_persisted_config=True)
    assert b_corrupt.list_repos() == []

    non_map_dir = tmp_path / "snap-non-map"
    non_map_dir.mkdir()
    (non_map_dir / "admin_config.json").write_text("[]", encoding="utf-8")
    b_non_map = IndexSnapshotBuilder(snapshot_dir=non_map_dir, load_persisted_config=True)
    assert b_non_map.list_repos() == []

    partial_dir = tmp_path / "snap-partial"
    partial_dir.mkdir()
    (partial_dir / "admin_config.json").write_bytes(
        orjson.dumps(
            {
                "enable_embeddings": True,
                "history_depth": 120,
                "max_snapshots": 4,
                "poll_interval_seconds": 15,
                "repos": [
                    "not-a-mapping",
                    {"repo_id": 0, "slug": "bad/id"},
                    {"repo_id": 3, "slug": "acme/valid", "forge": "github"},
                ],
            }
        )
    )
    b_partial = IndexSnapshotBuilder(snapshot_dir=partial_dir, load_persisted_config=True)
    assert b_partial.history_depth == 120 and b_partial.max_snapshots == 4 and b_partial.poll_interval_seconds == 15
    assert [r.repo_id for r in b_partial.list_repos()] == [3]

    # 2. apply_admin_config validation errors
    for bad_payload in (
        {"enable_embeddings": "yes"},
        {"history_depth": 0},
        {"history_depth": True},
        {"max_snapshots": 0},
        {"poll_interval_seconds": -5},
        {"repos": "not-list"},
        {"repos": ["not-obj"]},
    ):
        with pytest.raises(ValueError):
            b_partial.apply_admin_config(bad_payload)

    assert b_partial.find_repo_by_forge_slug("github", "acme/missing") is None
    assert b_partial.resolve_worktree_path(999) is None

    # 3. Real git repo with 2 commits, shallow fallback, askpass redaction, semantic warning, and worktree fallbacks
    repo_dir = tmp_path / "repo"
    sha1 = _init_git_repo(repo_dir, initial_content="v1")
    sha2 = _add_commit(repo_dir, "v2")
    eidos_ok = _write_stub_eidos_cli(tmp_path / "eidos-ok")

    snap_dir = tmp_path / "snaps-main"
    host_env = {"GIT_SECRET_ENV": "ghp_superSecretValue12345"}
    builder = IndexSnapshotBuilder(
        snapshot_dir=snap_dir,
        eidos_binary=str(eidos_ok),
        history_depth=1,
        max_snapshots=3,
        max_worktrees_per_repo=2,
        max_rebuild_queue=1,
        host_env=host_env,
        repos=[
            RepoIndexConfig(
                repo_id=1,
                slug="acme/main",
                forge="github",
                local_path=str(repo_dir),
                token_env="GIT_SECRET_ENV",
            ),
            RepoIndexConfig(repo_id=2, slug="acme/disabled", forge="github", index_enabled=False),
            RepoIndexConfig(repo_id=3, slug="acme/nosrc", forge="bare_git"),
            RepoIndexConfig(repo_id=4, slug="acme/missing-path", forge="bare_git", local_path=str(tmp_path / "nope")),
        ],
        load_persisted_config=False,
    )

    # Before any snapshot: resolve_worktree_path falls back to local_path (repo 1) or None (repo 3)
    assert builder.resolve_worktree_path(1) == repo_dir
    assert builder.resolve_worktree_path(3) is None

    # Build branch tip (sha=None) exercises default branch resolution and askpass helper
    m_tip = builder.build_snapshot_sync(1)
    assert m_tip.commit_sha == sha2
    assert builder.resolve_worktree_path(1) == (snap_dir / "repos" / "1" / "worktrees" / sha2).resolve()

    # Shallow fetch fallback when requesting older sha1 with history_depth=1; Finding #4: latest.json MUST stay on sha2!
    m_old = builder.build_snapshot_sync(1, sha=sha1)
    assert m_old.commit_sha == sha1
    latest_after_old = builder.store.get_latest_manifest(1)
    assert latest_after_old is not None and latest_after_old.commit_sha == sha2

    # Fresh builder (empty LRU) resolves both explicit sha and latest manifest (still sha2) from worktrees on disk
    restarted = IndexSnapshotBuilder(
        snapshot_dir=snap_dir,
        repos=[RepoIndexConfig(repo_id=1, slug="acme/main", forge="github", local_path=str(repo_dir))],
        load_persisted_config=False,
    )
    assert restarted.resolve_worktree_path(1, sha=sha1) == (snap_dir / "repos" / "1" / "worktrees" / sha1)
    assert restarted.resolve_worktree_path(1) == (snap_dir / "repos" / "1" / "worktrees" / sha2)

    # Finding #8: verify _run_git passes hardened -c flags (and protocol.file.allow=never for remote HTTPS repos)
    seen_argvs: list[list[str]] = []
    real_run = subprocess.run

    def _capture_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        seen_argvs.append(list(cmd))
        return real_run(["git", "--version"], capture_output=True, text=True, check=False)

    with monkeypatch.context() as mp:
        mp.setattr(subprocess, "run", _capture_run)
        remote_repo = RepoIndexConfig(repo_id=10, slug="acme/remote", forge="github")
        builder._run_git(["ls-remote", "https://github.com/acme/remote.git"], repo=remote_repo)
    assert seen_argvs
    remote_argv = seen_argvs[0]
    for flag in (
        "protocol.ext.allow=never",
        "http.followRedirects=false",
        "core.hooksPath=/dev/null",
        "core.fsmonitor=false",
        "protocol.file.allow=never",
    ):
        assert flag in remote_argv

    # _run_git error redacts secret from stderr + TimeoutExpired raises 504
    with pytest.raises(IndexServiceError) as exc_git:
        builder._run_git(
            ["log", "-n", "1", "ghp_superSecretValue12345"],
            cwd=repo_dir,
            repo=builder.get_repo(1) or RepoIndexConfig(repo_id=1, slug="acme/main"),
        )
    assert exc_git.value.status_code == 502
    assert "ghp_superSecretValue12345" not in str(exc_git.value)
    assert "[REDACTED]" in str(exc_git.value)

    def _raise_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["git"], timeout=1)

    with monkeypatch.context() as mp:
        mp.setattr(subprocess, "run", _raise_timeout)
        with pytest.raises(IndexServiceError) as exc_to:
            builder._run_git(
                ["status"],
                cwd=repo_dir,
                repo=RepoIndexConfig(repo_id=1, slug="acme/main", forge="gitlab", token_env="GIT_SECRET_ENV"),
            )
        assert exc_to.value.status_code == 504

    # build_snapshot_sync errors: unknown repo (404), disabled repo (409), bare_git without source (400), bad branch (400)
    with pytest.raises(IndexServiceError) as exc_404:
        builder.build_snapshot_sync(999)
    assert exc_404.value.status_code == 404
    with pytest.raises(IndexServiceError) as exc_409:
        builder.build_snapshot_sync(2)
    assert exc_409.value.status_code == 409
    with pytest.raises(IndexServiceError) as exc_400:
        builder.build_snapshot_sync(3)
    assert exc_400.value.status_code == 400
    with pytest.raises(IndexServiceError) as exc_branch:
        builder.build_snapshot_sync(1, branch="-evil..ref")
    assert exc_branch.value.status_code == 400

    # Sync CLI failure (502), missing index.db (502), and semantic sync failure (soft embedding_warning)
    bad_sync_cli = tmp_path / "eidos-fail-sync"
    bad_sync_cli.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write('sync boom\\n')\nraise SystemExit(1)\n")
    os.chmod(bad_sync_cli, 0o755)
    b_fail_sync = IndexSnapshotBuilder(
        snapshot_dir=tmp_path / "snaps-fail-sync",
        eidos_binary=str(bad_sync_cli),
        repos=[RepoIndexConfig(repo_id=1, slug="acme/main", local_path=str(repo_dir))],
        load_persisted_config=False,
    )
    with pytest.raises(IndexServiceError) as exc_sync:
        b_fail_sync.build_snapshot_sync(1)
    assert exc_sync.value.status_code == 502
    assert b_fail_sync.list_repo_summaries()[0]["last_error"] is not None

    no_db_cli = tmp_path / "eidos-no-db"
    no_db_cli.write_text(f"#!{sys.executable}\nprint('{{}}')\n")
    os.chmod(no_db_cli, 0o755)
    b_no_db = IndexSnapshotBuilder(
        snapshot_dir=tmp_path / "snaps-no-db",
        eidos_binary=str(no_db_cli),
        repos=[RepoIndexConfig(repo_id=1, slug="acme/main", local_path=str(repo_dir))],
        load_persisted_config=False,
    )
    with pytest.raises(IndexServiceError) as exc_nodb:
        b_no_db.build_snapshot_sync(1)
    assert exc_nodb.value.status_code == 502

    sem_fail_cli = tmp_path / "eidos-sem-fail"
    sem_fail_cli.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sqlite3, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['index', 'sync']:\n"
        "    d = pathlib.Path.cwd() / 'eidos' / '.cache'\n"
        "    d.mkdir(parents=True, exist_ok=True)\n"
        "    c = sqlite3.connect(str(d / 'index.db'))\n"
        "    c.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)')\n"
        "    c.execute(\"INSERT OR REPLACE INTO metadata VALUES ('schema_version', '2.0')\")\n"
        "    c.commit(); c.close(); raise SystemExit(0)\n"
        "sys.stderr.write('weights missing\\n')\n"
        "raise SystemExit(1)\n"
    )
    os.chmod(sem_fail_cli, 0o755)
    b_sem_warn = IndexSnapshotBuilder(
        snapshot_dir=tmp_path / "snaps-sem-warn",
        eidos_binary=str(sem_fail_cli),
        enable_embeddings=True,
        model_dir=tmp_path / "models",
        repos=[RepoIndexConfig(repo_id=1, slug="acme/main", local_path=str(repo_dir))],
        load_persisted_config=False,
    )
    m_warn = b_sem_warn.build_snapshot_sync(1)
    assert m_warn.has_embeddings is False
    assert m_warn.embedding_warning == "weights missing"

    # 4. Async enqueue_rebuild (404, 409, wait=True, dedup already_running/wait, queue 429) and poller lifecycle
    async def _run() -> None:
        with pytest.raises(IndexServiceError) as e404:
            await builder.enqueue_rebuild(999)
        assert e404.value.status_code == 404
        with pytest.raises(IndexServiceError) as e409:
            await builder.enqueue_rebuild(2)
        assert e409.value.status_code == 409

        # Slow build hook to deterministically test dedup (already_running + wait=True) and 429 queue full
        gate = asyncio.Event()
        orig_build = builder.build_snapshot

        async def _slow_build(repo_id: int, *, sha: str | None = None, branch: str | None = None) -> Any:
            await gate.wait()
            return await orig_build(repo_id, sha=sha, branch=branch)

        with monkeypatch.context() as mp:
            mp.setattr(builder, "build_snapshot", _slow_build)
            st1, mf1 = await builder.enqueue_rebuild(1, sha=sha2, wait=False)
            assert st1 == "queued" and mf1 is None
            st_dup, mf_dup = await builder.enqueue_rebuild(1, sha=sha2, wait=False)
            assert st_dup == "already_running" and mf_dup is None

            # Different key exceeds max_rebuild_queue=1 -> 429
            with pytest.raises(IndexServiceError) as e429:
                await builder.enqueue_rebuild(1, sha=sha1, wait=False)
            assert e429.value.status_code == 429

            waiter = asyncio.create_task(builder.enqueue_rebuild(1, sha=sha2, wait=True))
            await asyncio.sleep(0.02)
            gate.set()
            st_wait, mf_wait = await waiter
            assert st_wait == "built" and mf_wait is not None and mf_wait.commit_sha == sha2

        # Direct wait=True on empty queue
        st_sync, mf_sync = await builder.enqueue_rebuild(1, sha=sha2, wait=True)
        assert st_sync == "built" and mf_sync is not None

        # poll_once detects new commit (sha3), skips disabled/nosrc/unreachable repos, then becomes no-op
        sha3 = _add_commit(repo_dir, "v3")
        triggered = await builder.poll_once()
        assert triggered == [1]
        for task in list(builder._inflight.values()):
            await task
        latest_after = builder.store.get_latest_manifest(1)
        assert latest_after is not None and latest_after.commit_sha == sha3
        assert await builder.poll_once() == []

        # start_poller (0s no-op, active loop + idempotent second call) + aclose cancels poller and inflight task
        builder.poll_interval_seconds = 0
        builder.start_poller()
        assert builder._poller_task is None

        builder.poll_interval_seconds = 1
        builder.start_poller()
        first_poller = builder._poller_task
        assert first_poller is not None
        builder.start_poller()
        assert builder._poller_task is first_poller
        await asyncio.sleep(0.05)

        never = asyncio.Event()

        async def _hang_build(_repo_id: int, *, sha: str | None = None, branch: str | None = None) -> Any:
            await never.wait()
            return m_tip

        with monkeypatch.context() as mp:
            mp.setattr(builder, "build_snapshot", _hang_build)
            await builder.enqueue_rebuild(1, sha=sha1, wait=False)
            await builder.aclose()
        assert builder._poller_task is None and builder._inflight == {}

    asyncio.run(_run())


def test_index_http_app_webhooks_rebuild_context_and_routing_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify HTTP error/validation branches across rebuild, admin config, webhooks, context, blast-radius, and service routing."""
    with pytest.raises(ValueError, match="max_body_bytes"):
        build_index_http_app(max_body_bytes=0)
    with pytest.raises(ValueError, match="max_webhook_bytes"):
        build_index_http_app(max_webhook_bytes=0)

    async def _run() -> None:
        host_env = {
            "FACTORY_API_TOKEN": "admin-tok",
            "INDEX_READ_TOKEN": "read-tok",
            "GH_SECRET": "gh-sec",
            "GL_SECRET": "gl-sec",
        }
        admin_hdr = {"Authorization": "Bearer admin-tok"}
        read_hdr = {"Authorization": "Bearer read-tok"}

        # 1. App without snapshot_builder returns clean 503/404/empty responses
        bare_app = build_index_http_app(snapshot_builder=None, host_env=host_env)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bare_app), base_url="http://test") as client:
            assert (await client.get("/v1/repos", headers=read_hdr)).json() == {"items": []}
            assert (await client.get("/v1/repos/1/index-snapshot", headers=read_hdr)).status_code == 404
            assert (await client.post("/v1/repos/1/index-snapshot/rebuild", headers=admin_hdr)).status_code == 503
            assert (await client.get("/v1/admin/config", headers=admin_hdr)).status_code == 503
            assert (await client.put("/v1/admin/config", headers=admin_hdr, json={})).status_code == 503
            assert (await client.post("/webhooks/github", json={})).status_code == 503
            assert (await client.post("/webhooks/gitlab", json={})).status_code == 503
            assert (
                await client.post("/v1/context", headers=read_hdr, json={"repo_id": 1, "component": "SYS"})
            ).status_code == 404
            assert (await client.post("/v1/context", headers=read_hdr, json={"component": "SYS"})).status_code == 404

        # 2. Full app with builder, embeddings server, and multi-repo routing
        repo_dir = tmp_path / "src"
        sha1 = _init_git_repo(repo_dir, initial_content="v1")
        eidos_bin = _write_stub_eidos_cli(tmp_path / "stub-eidos")
        snap_dir = tmp_path / "snaps"
        builder = IndexSnapshotBuilder(
            snapshot_dir=snap_dir,
            eidos_binary=str(eidos_bin),
            max_rebuild_queue=1,
            host_env=host_env,
            repos=[
                RepoIndexConfig(
                    repo_id=1,
                    slug="acme/gh",
                    forge="github",
                    local_path=str(repo_dir),
                    webhook_secret_env="GH_SECRET",
                ),
                RepoIndexConfig(
                    repo_id=2,
                    slug="acme/gl",
                    forge="gitlab",
                    local_path=str(repo_dir),
                    webhook_secret_env="GL_SECRET",
                ),
                RepoIndexConfig(
                    repo_id=3,
                    slug="acme/gh-off",
                    forge="github",
                    local_path=str(repo_dir),
                    webhook_secret_env="GH_SECRET",
                    index_enabled=False,
                ),
                RepoIndexConfig(
                    repo_id=4,
                    slug="acme/gl-off",
                    forge="gitlab",
                    local_path=str(repo_dir),
                    webhook_secret_env="GL_SECRET",
                    index_enabled=False,
                ),
                RepoIndexConfig(
                    repo_id=5,
                    slug="acme/gh-nosec",
                    forge="github",
                    webhook_secret_env="MISSING_SECRET_ENV",
                ),
                RepoIndexConfig(
                    repo_id=6,
                    slug="acme/gl-nosec",
                    forge="gitlab",
                    webhook_secret_env="MISSING_SECRET_ENV",
                ),
            ],
            load_persisted_config=False,
        )
        emb_srv = EmbeddingServer(enabled=False)
        svc = ReadOnlyIndexService(snapshot_builder=builder, eidos_binary=str(eidos_bin))
        app = build_index_http_app(
            svc,
            snapshot_builder=builder,
            embedding_server=emb_srv,
            host_env=host_env,
            max_body_bytes=4096,
            max_webhook_bytes=4096,
        )

        try:
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
            ):
                # Rebuild endpoint validation & execution
                assert (await client.post("/v1/repos/abc/index-snapshot/rebuild", headers=admin_hdr)).status_code == 400
                assert (
                    await client.post("/v1/repos/1/index-snapshot/rebuild", headers=admin_hdr, content=b"{bad")
                ).status_code == 400
                assert (
                    await client.post("/v1/repos/1/index-snapshot/rebuild", headers=admin_hdr, json={"sha": 123})
                ).status_code == 400
                assert (
                    await client.post("/v1/repos/1/index-snapshot/rebuild", headers=admin_hdr, json={"branch": 123})
                ).status_code == 400
                assert (
                    await client.post(
                        "/v1/repos/1/index-snapshot/rebuild", headers=admin_hdr, json={"branch": "main..other"}
                    )
                ).status_code == 400
                assert (
                    await client.post("/v1/repos/1/index-snapshot/rebuild", headers=admin_hdr, json={"wait": "yes"})
                ).status_code == 400
                assert (
                    await client.post("/v1/repos/99/index-snapshot/rebuild", headers=admin_hdr, content=b"")
                ).status_code == 404

                built_res = await client.post(
                    "/v1/repos/1/index-snapshot/rebuild",
                    headers=admin_hdr,
                    json={"sha": sha1, "wait": True},
                )
                assert built_res.status_code == 200
                assert built_res.json()["status"] == "built"

                queued_res = await client.post("/v1/repos/2/index-snapshot/rebuild", headers=admin_hdr, content=b"")
                assert queued_res.status_code == 202
                for t in list(builder._inflight.values()):
                    await t

                # GET /v1/admin/config & PUT /v1/admin/config (including poller start + embeddings toggle)
                get_cfg = await client.get("/v1/admin/config", headers=admin_hdr)
                assert get_cfg.status_code == 200
                assert get_cfg.json()["embeddings"]["enabled"] is False
                assert (await client.put("/v1/admin/config", headers=admin_hdr, content=b"{bad")).status_code == 400
                put_cfg = await client.put(
                    "/v1/admin/config",
                    headers=admin_hdr,
                    json={"enable_embeddings": True, "poll_interval_seconds": 60},
                )
                assert put_cfg.status_code == 200
                assert emb_srv.enabled is True
                assert builder._poller_task is not None
                await builder.aclose()
                await client.put(
                    "/v1/admin/config",
                    headers=admin_hdr,
                    json={"enable_embeddings": False, "poll_interval_seconds": 0},
                )

                # Snapshot GET error paths: store IndexServiceError + vanished artifact file -> 404
                with monkeypatch.context() as mp:

                    def _err_get(*_a: Any, **_k: Any) -> Any:
                        raise IndexServiceError("boom", status_code=503, public_message="store offline")

                    mp.setattr(builder.store, "get_snapshot", _err_get)
                    err_snap = await client.get("/v1/repos/1/index-snapshot", headers=read_hdr)
                    assert err_snap.status_code == 503

                found_snap = builder.store.get_snapshot(1, "latest", encoding="zstd")
                assert found_snap is not None
                found_snap[1].unlink()
                with monkeypatch.context() as mp:
                    mp.setattr(builder.store, "get_snapshot", lambda *_a, **_k: found_snap)
                    gone = await client.get("/v1/repos/1/index-snapshot", headers=read_hdr)
                    assert gone.status_code == 404

                # GitHub webhook edge cases
                assert (await client.post("/webhooks/github", content=b"x" * 5000)).status_code == 413
                assert (await client.post("/webhooks/github", content=b"{bad")).status_code == 400
                assert (await client.post("/webhooks/github", json=[])).status_code == 400
                assert (await client.post("/webhooks/github", json={"repository": {}})).status_code == 400
                assert (
                    await client.post("/webhooks/github", json={"repository": {"full_name": "acme/unknown"}})
                ).status_code == 404

                gh_nosec_body = orjson.dumps(
                    {"ref": "refs/heads/main", "after": sha1, "repository": {"full_name": "acme/gh-nosec"}}
                )
                assert (
                    await client.post(
                        "/webhooks/github",
                        headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=deadbeef"},
                        content=gh_nosec_body,
                    )
                ).status_code == 503

                gh_ping = orjson.dumps({"repository": {"full_name": "acme/gh"}})
                assert (
                    await client.post(
                        "/webhooks/github",
                        headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": _gh_sig("gh-sec", gh_ping)},
                        content=gh_ping,
                    )
                ).json()["status"] == "ignored"

                gh_off = orjson.dumps(
                    {"ref": "refs/heads/main", "after": sha1, "repository": {"full_name": "acme/gh-off"}}
                )
                assert (
                    await client.post(
                        "/webhooks/github",
                        headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _gh_sig("gh-sec", gh_off)},
                        content=gh_off,
                    )
                ).json()["reason"] == "index_disabled"

                # GitLab webhook edge cases
                assert (await client.post("/webhooks/gitlab", content=b"x" * 5000)).status_code == 413
                assert (await client.post("/webhooks/gitlab", content=b"{bad")).status_code == 400
                assert (await client.post("/webhooks/gitlab", json=[])).status_code == 400
                assert (await client.post("/webhooks/gitlab", json={"project": {}})).status_code == 400
                assert (
                    await client.post("/webhooks/gitlab", json={"project": {"path_with_namespace": "acme/unknown"}})
                ).status_code == 404

                gl_nosec = orjson.dumps(
                    {
                        "object_kind": "push",
                        "ref": "refs/heads/main",
                        "after": sha1,
                        "project": {"path_with_namespace": "acme/gl-nosec"},
                    }
                )
                assert (
                    await client.post(
                        "/webhooks/gitlab",
                        headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "x"},
                        content=gl_nosec,
                    )
                ).status_code == 503

                gl_bad_tok = orjson.dumps(
                    {
                        "object_kind": "push",
                        "ref": "refs/heads/main",
                        "after": sha1,
                        "project": {"path_with_namespace": "acme/gl"},
                    }
                )
                assert (
                    await client.post(
                        "/webhooks/gitlab",
                        headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "wrong"},
                        content=gl_bad_tok,
                    )
                ).status_code == 401

                gl_tag = orjson.dumps(
                    {
                        "object_kind": "push",
                        "ref": "refs/tags/v1",
                        "after": sha1,
                        "project": {"path_with_namespace": "acme/gl"},
                    }
                )
                assert (
                    await client.post(
                        "/webhooks/gitlab",
                        headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-sec"},
                        content=gl_tag,
                    )
                ).json()["status"] == "ignored"

                gl_feat = orjson.dumps(
                    {
                        "object_kind": "push",
                        "ref": "refs/heads/feat",
                        "after": sha1,
                        "project": {"path_with_namespace": "acme/gl"},
                    }
                )
                assert (
                    await client.post(
                        "/webhooks/gitlab",
                        headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-sec"},
                        content=gl_feat,
                    )
                ).json()["reason"] == "non_default_branch"

                gl_off = orjson.dumps(
                    {
                        "object_kind": "push",
                        "ref": "refs/heads/main",
                        "after": sha1,
                        "project": {"path_with_namespace": "acme/gl-off"},
                    }
                )
                assert (
                    await client.post(
                        "/webhooks/gitlab",
                        headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-sec"},
                        content=gl_off,
                    )
                ).json()["reason"] == "index_disabled"

                # Webhook enqueue error propagation (429) on both GitHub & GitLab
                async def _raise_429(*_a: Any, **_k: Any) -> Any:
                    raise IndexServiceError("queue full", status_code=429, public_message="queue full")

                with monkeypatch.context() as mp:
                    mp.setattr(builder, "enqueue_rebuild", _raise_429)
                    gh_push = orjson.dumps(
                        {"ref": "refs/heads/main", "after": sha1, "repository": {"full_name": "acme/gh"}}
                    )
                    assert (
                        await client.post(
                            "/webhooks/github",
                            headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _gh_sig("gh-sec", gh_push)},
                            content=gh_push,
                        )
                    ).status_code == 429
                    assert (
                        await client.post(
                            "/webhooks/gitlab",
                            headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-sec"},
                            content=gl_bad_tok,
                        )
                    ).status_code == 429

                # Context & blast-radius input validation + multi-repo ambiguity (400) + valid blast-radius (200)
                for bad_ctx in (
                    {"files": "not-list"},
                    {"component": 123},
                    {"components": "not-list"},
                    {"tier": 123},
                    {"repo_id": 0},
                    {"sha": 123},
                ):
                    assert (await client.post("/v1/context", headers=read_hdr, json=bad_ctx)).status_code == 400
                # Multi-repo without repo_id -> 400 from ReadOnlyIndexService._resolve_repo_root
                assert (
                    await client.post("/v1/context", headers=read_hdr, json={"component": "SYS-TEST"})
                ).status_code == 400

                for bad_br in (
                    {"target": 123},
                    {"target": "SYS-TEST", "depth": True},
                    {"target": "SYS-TEST", "min_confidence": 5},
                    {"target": "SYS-TEST", "repo_id": 0},
                    {"target": "SYS-TEST", "sha": 99},
                ):
                    assert (await client.post("/v1/blast-radius", headers=read_hdr, json=bad_br)).status_code == 400

                ok_br = await client.post(
                    "/v1/blast-radius",
                    headers=read_hdr,
                    json={"target": "SYS-TEST", "repo_id": 1, "sha": sha1},
                )
                assert ok_br.status_code == 200
                assert ok_br.json()["target"] == "SYS-TEST"

                # Single-repo builder default & sha-only routing in ReadOnlyIndexService
                single_builder = IndexSnapshotBuilder(
                    snapshot_dir=tmp_path / "single-snaps",
                    eidos_binary=str(eidos_bin),
                    repos=[RepoIndexConfig(repo_id=1, slug="acme/only", local_path=str(repo_dir))],
                    load_persisted_config=False,
                )
                single_builder.build_snapshot_sync(1, sha=sha1)
                single_svc = ReadOnlyIndexService(snapshot_builder=single_builder, eidos_binary=str(eidos_bin))
                res_default = await single_svc.aget_context(component="SYS-TEST")
                assert sha1 in res_default["cwd"]
                res_sha = await single_svc.aget_context(component="SYS-TEST", sha=sha1)
                assert sha1 in res_sha["cwd"]
                with pytest.raises(IndexServiceError) as exc_miss_sha:
                    await single_svc.aget_context(component="SYS-TEST", sha="0" * 40)
                assert exc_miss_sha.value.status_code == 404

                # Non-dict JSON from CLI -> 502
                with pytest.raises(IndexServiceError) as exc_nondict:
                    ReadOnlyIndexService._parse_cli_output(0, "[]", "")
                assert exc_nondict.value.status_code == 502
        finally:
            await emb_srv.aclose()
            await builder.aclose()

    asyncio.run(_run())


def test_audit_regressions_content_addressed_local_path_and_1mib_webhook(tmp_path: Path) -> None:
    """Verify Findings #4 (content-addressed artifacts + legacy fallback), #8 (local_path rejected on HTTP), and #12 (1 MiB webhook cap)."""
    # 1. Finding #4: rebuilding the same (repo_id, commit_sha, schema) with different DB bytes creates a new content-addressed
    #    filename without overwriting the previous artifact; legacy index.db.zst still resolves as fallback.
    store = FilesystemSnapshotStore(tmp_path / "snaps")
    sha = "c" * 40
    db_v1 = tmp_path / "v1.db"
    db_v2 = tmp_path / "v2.db"
    db_v1.write_bytes(b"SQLite format 3\x00" + b"A" * 128)
    db_v2.write_bytes(b"SQLite format 3\x00" + b"B" * 128)

    m1 = store.publish_snapshot(
        repo_id=1,
        commit_sha=sha,
        schema_version="2.0",
        embedding_schema_version="v1",
        uncompressed_db_path=db_v1,
        has_embeddings=False,
        max_snapshots=3,
    )
    snap1 = store.get_snapshot(1, sha, encoding="zstd")
    assert snap1 is not None
    old_artifact = snap1[1]
    assert old_artifact.name == f"index.{m1.uncompressed_sha256[:16]}.db.zst"

    m2 = store.publish_snapshot(
        repo_id=1,
        commit_sha=sha,
        schema_version="2.0",
        embedding_schema_version="v1",
        uncompressed_db_path=db_v2,
        has_embeddings=False,
        max_snapshots=3,
    )
    snap2 = store.get_snapshot(1, sha, encoding="zstd")
    assert snap2 is not None
    new_artifact = snap2[1]
    assert new_artifact != old_artifact
    assert old_artifact.is_file() and new_artifact.is_file()
    assert hashlib.sha256(zstd.decompress(old_artifact.read_bytes())).hexdigest() == m1.uncompressed_sha256
    assert hashlib.sha256(zstd.decompress(new_artifact.read_bytes())).hexdigest() == m2.uncompressed_sha256

    # Legacy fallback: if content-addressed file is replaced by legacy index.db.zst, get_snapshot still resolves it
    legacy_path = new_artifact.with_name("index.db.zst")
    new_artifact.rename(legacy_path)
    snap_legacy = store.get_snapshot(1, "latest", encoding="zstd")
    assert snap_legacy is not None and snap_legacy[1] == legacy_path

    # 2. Finding #8 & #12: HTTP PUT /v1/admin/config rejects local_path (400), and default 1 MiB webhook cap accepts 300 KiB push
    async def _run() -> None:
        host_env = {"FACTORY_API_TOKEN": "admin-tok", "INDEX_READ_TOKEN": "read-tok", "GH_SECRET": "gh-sec"}
        admin_hdr = {"Authorization": "Bearer admin-tok"}
        builder = IndexSnapshotBuilder(
            snapshot_dir=tmp_path / "http-snaps",
            host_env=host_env,
            repos=[RepoIndexConfig(repo_id=1, slug="acme/big-push", forge="github", webhook_secret_env="GH_SECRET")],
            load_persisted_config=False,
        )
        app = build_index_http_app(snapshot_builder=builder, host_env=host_env)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # Reject non-empty local_path via HTTP admin API
                bad_lp = await client.put(
                    "/v1/admin/config",
                    headers=admin_hdr,
                    json={
                        "repos": [
                            {
                                "repo_id": 1,
                                "slug": "acme/big-push",
                                "forge": "github",
                                "local_path": "/etc",
                            }
                        ]
                    },
                )
                assert bad_lp.status_code == 400
                assert "local_path" in bad_lp.json()["error"]

                # Reject SSRF api_base_url via HTTP admin API
                bad_api = await client.put(
                    "/v1/admin/config",
                    headers=admin_hdr,
                    json={
                        "repos": [
                            {
                                "repo_id": 1,
                                "slug": "acme/big-push",
                                "forge": "github",
                                "api_base_url": "https://user:secret@ghe.example.com/api/v3",
                            }
                        ]
                    },
                )
                assert bad_api.status_code == 400

                # Finding #12: 300 KiB GitHub push webhook (> 256 KiB DEFAULT_MAX_INDEX_BODY_BYTES, < 1 MiB default webhook cap)
                big_payload = orjson.dumps(
                    {
                        "ref": "refs/heads/feature-many-commits",
                        "after": sha,
                        "repository": {"full_name": "acme/big-push"},
                        "commits": [{"id": sha, "message": "x" * 2048} for _ in range(150)],
                    }
                )
                assert len(big_payload) > 256 * 1024
                big_res = await client.post(
                    "/webhooks/github",
                    headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _gh_sig("gh-sec", big_payload)},
                    content=big_payload,
                )
                assert big_res.status_code == 200
                assert big_res.json()["reason"] == "non_default_branch"
        finally:
            await builder.aclose()

    asyncio.run(_run())
