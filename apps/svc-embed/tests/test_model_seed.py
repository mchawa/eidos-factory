"""Tests for idempotent Harrier ONNX model seeding, atomic manifest-last upload, and SHA-256 verification."""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import orjson
import pytest
from pydantic import ValidationError

from factory_core.storage import (
    FilesystemSnapshotStore,
    ObjectNotFoundError,
    StorageError,
    StoredObjectMeta,
)
from svc_embed import (
    MODEL_MANIFEST_FILENAME,
    MODEL_MANIFEST_SCHEMA_VERSION,
    EmbeddingWorkerPool,
    ModelIntegrityError,
    ModelManifest,
    ModelManifestFile,
    ModelSeedError,
    build_svc_embed_app,
    seed_model_to_store,
    sync_model_cache_from_store,
)
from svc_embed.services.model_seed import main as model_seed_main
from svc_embed.services.model_sync import MAX_MANIFEST_BYTES, read_model_manifest, validate_manifest_rel_path


def _populate_harrier_dir(
    model_dir: Path, *, variant: str = "quantized", extra: dict[str, bytes] | None = None
) -> dict[str, bytes]:
    onnx_name = {
        "quantized": "onnx/model_quantized.onnx",
        "fp16": "onnx/model_fp16.onnx",
        "fp32": "onnx/model.onnx",
    }[variant]
    files: dict[str, bytes] = {
        "config.json": b'{"architectures":["Qwen3Model"],"hidden_size":1024}',
        "tokenizer.json": b'{"version":"1.0","vocab":{"a":1}}',
        "tokenizer_config.json": b'{"model_max_length":32768}',
        onnx_name: b"onnx-graph-bytes-v1",
        f"{onnx_name}_data": b"onnx-weights-bytes-0123456789abcdef",
    }
    if extra:
        files.update(extra)
    for rel, content in files.items():
        target = model_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return files


def _write_fake_embed_worker(script_path: Path, *, echo_offline: bool = False) -> list[str]:
    script_path.write_text(
        f"""import base64, os, struct, sys, orjson
offline = os.environ.get("HF_HUB_OFFLINE", "")
model_id = f"harrier-offline={{offline}}" if {echo_offline!r} else "onnx-community/harrier-oss-v1-0.6b-ONNX"
sys.stdout.write(orjson.dumps({{"ready": True, "model_id": model_id, "embedding_dim": 4}}).decode() + "\\n")
sys.stdout.flush()
for line in sys.stdin:
    req = orjson.loads(line)
    if req.get("op") == "shutdown":
        sys.stdout.write(orjson.dumps({{"id": req.get("id"), "ok": True}}).decode() + "\\n")
        sys.stdout.flush()
        break
    emb = base64.b64encode(struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)).decode("ascii")
    sys.stdout.write(orjson.dumps({{
        "id": req["id"],
        "model_id": model_id,
        "embedding_dim": 4,
        "embeddings_b64": [emb for _ in req.get("texts", [])],
    }}).decode() + "\\n")
    sys.stdout.flush()
""",
        encoding="utf-8",
    )
    return [sys.executable, str(script_path)]


class _RecordingStore(FilesystemSnapshotStore):
    """FilesystemSnapshotStore wrapper recording upload keys in exact order and optionally injecting failures."""

    def __init__(self, root_dir: Path, *, fail_on_put_index: int | None = None) -> None:
        super().__init__(root_dir)
        self.put_keys: list[str] = []
        self.fail_on_put_index = fail_on_put_index
        self._put_count = 0

    async def put_object_file(
        self,
        key: str,
        source_path: Path,
        *,
        content_type: str = "application/octet-stream",
        content_sha256: str | None = None,
    ) -> StoredObjectMeta:
        self._put_count += 1
        if self.fail_on_put_index is not None and self._put_count == self.fail_on_put_index:
            raise StorageError(f"Simulated upload failure on '{key}'")
        self.put_keys.append(key)
        return await super().put_object_file(key, source_path, content_type=content_type, content_sha256=content_sha256)

    async def put_object_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> StoredObjectMeta:
        self._put_count += 1
        self.put_keys.append(key)
        return await super().put_object_bytes(key, data, content_type=content_type)


@pytest.mark.invariant
def test_model_seed_atomic_idempotent_and_integrity_verification(tmp_path: Path) -> None:
    """Verify INV-EMBED-MODEL-SEED-INTEGRITY: payload-first atomic upload, idempotency, offline sync, and fail-closed /readyz."""

    async def _run() -> None:
        # 1. Seed from local directory; verify transient/sidecar files are skipped and manifest is uploaded LAST.
        src_dir = tmp_path / "harrier-src"
        expected_files = _populate_harrier_dir(
            src_dir,
            extra={
                ".manifest.json": b'{"ignored": true}',
                MODEL_MANIFEST_FILENAME: b'{"stale": true}',
                "onnx/temp.part": b"partial",
                "model_setup.lock": b"",
                ".verify-abc123": b"tmp",
            },
        )
        # Only real model files should be published.
        expected_payload_rels = {
            "config.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "onnx/model_quantized.onnx",
            "onnx/model_quantized.onnx_data",
        }
        assert expected_payload_rels <= set(expected_files)

        store_root = tmp_path / "rustfs"
        prefix = "models/harrier-oss-v1-0.6b/quantized"
        recorder = _RecordingStore(store_root)
        # Also place an unrelated sibling prefix to verify trailing-slash prefix isolation.
        await recorder.put_object_bytes(f"{prefix}-other/unrelated.bin", b"noise")
        recorder.put_keys.clear()

        res_seed = await seed_model_to_store(
            s3_prefix=f"{prefix}/",
            variant="quantized",
            local_dir=src_dir,
            store=recorder,
        )
        assert res_seed.action == "seeded"
        assert res_seed.prefix == prefix
        assert res_seed.files_uploaded == len(expected_payload_rels)
        assert res_seed.manifest_key == f"{prefix}/{MODEL_MANIFEST_FILENAME}"
        assert res_seed.manifest.schema_version == MODEL_MANIFEST_SCHEMA_VERSION
        assert recorder.put_keys[-1] == f"{prefix}/{MODEL_MANIFEST_FILENAME}"
        assert set(recorder.put_keys[:-1]) == {f"{prefix}/{rel}" for rel in expected_payload_rels}

        # 2. Second seed without --force is an idempotent no-op.
        recorder.put_keys.clear()
        res_skip = await seed_model_to_store(
            s3_prefix=prefix,
            variant="quantized",
            local_dir=src_dir,
            store=recorder,
        )
        assert res_skip.action == "skipped"
        assert res_skip.files_uploaded == 0
        assert recorder.put_keys == []

        # 3. --force re-uploads payloads first and manifest last.
        res_force = await seed_model_to_store(
            s3_prefix=prefix,
            variant="quantized",
            local_dir=src_dir,
            force=True,
            store=recorder,
        )
        assert res_force.action == "seeded"
        assert res_force.files_uploaded == len(expected_payload_rels)
        assert recorder.put_keys[-1] == f"{prefix}/{MODEL_MANIFEST_FILENAME}"

        # 4. Partial upload failure MUST NOT publish model-manifest.json.
        partial_root = tmp_path / "rustfs-partial"
        failing_store = _RecordingStore(partial_root, fail_on_put_index=2)
        with pytest.raises(StorageError, match="Simulated upload failure"):
            await seed_model_to_store(
                s3_prefix=prefix,
                variant="quantized",
                local_dir=src_dir,
                store=failing_store,
            )
        assert f"{prefix}/{MODEL_MANIFEST_FILENAME}" not in failing_store.put_keys
        assert await failing_store.head_object(f"{prefix}/{MODEL_MANIFEST_FILENAME}") is None

        # 5. Partial upload fails integrity verification under HF_HUB_OFFLINE=1 (missing manifest).
        partial_models = tmp_path / "models-partial"
        sync_partial = await sync_model_cache_from_store(
            model_dir=partial_models,
            s3_prefix=prefix,
            store=failing_store,
            env={"HF_HUB_OFFLINE": "1"},
        )
        assert sync_partial.attempted is True
        assert sync_partial.succeeded is False
        assert sync_partial.manifest_verified is False
        assert sync_partial.integrity_error is True

        # 6. Full air-gapped svc-embed boot (HF_HUB_OFFLINE=1) syncs, verifies SHA-256, and passes /readyz + /v1/embed.
        synced_models = tmp_path / "models-ok"
        worker_argv = _write_fake_embed_worker(tmp_path / "worker.py", echo_offline=True)
        pool_ok = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            model_dir=synced_models,
            worker_argv=worker_argv,
            host_env={"HF_HUB_OFFLINE": "1"},
        )
        app_ok = build_svc_embed_app(
            pool=pool_ok,
            internal_token="airgap-tok",
            host_env={"HF_HUB_OFFLINE": "1"},
            model_store=recorder,
            model_s3_prefix=prefix,
            warm_on_startup=True,
        )
        async with app_ok.router.lifespan_context(app_ok):
            sr = app_ok.state.model_sync_result
            assert sr is not None and sr.succeeded is True
            assert sr.manifest_verified is True
            assert sr.integrity_error is False
            assert sr.files_downloaded == len(expected_payload_rels)
            assert not (synced_models / "unrelated.bin").exists()
            assert (synced_models / MODEL_MANIFEST_FILENAME).is_file()
            for rel in expected_payload_rels:
                assert (synced_models / rel).read_bytes() == expected_files[rel]

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_ok), base_url="http://test") as client:
                rz = await client.get("/readyz")
                assert rz.status_code == 200
                assert rz.json()["model_id"] == "harrier-offline=1"
                emb = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer airgap-tok"},
                    json={"texts": ["offline embedding"]},
                )
                assert emb.status_code == 200

        # Idempotent re-sync skips downloading verified files.
        res_resync = await sync_model_cache_from_store(
            model_dir=synced_models,
            s3_prefix=prefix,
            store=recorder,
            env={"HF_HUB_OFFLINE": "1"},
        )
        assert res_resync.succeeded is True
        assert res_resync.manifest_verified is True
        assert res_resync.files_downloaded == 0

        # 7. Corrupted payload in RustFS (same byte length, flipped byte) fails closed:
        #    worker pool is NOT warmed, /readyz returns 503, /v1/embed returns 503, corrupt local file is deleted.
        corrupt_root = tmp_path / "rustfs-corrupt"
        corrupt_store = FilesystemSnapshotStore(corrupt_root)
        await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=src_dir, store=corrupt_store)
        orig_cfg = expected_files["config.json"]
        flipped_cfg = bytes([orig_cfg[0] ^ 0xFF]) + orig_cfg[1:]
        assert len(flipped_cfg) == len(orig_cfg)
        await corrupt_store.put_object_bytes(f"{prefix}/config.json", flipped_cfg)

        corrupt_models = tmp_path / "models-corrupt"
        (corrupt_models / "config.json").parent.mkdir(parents=True, exist_ok=True)
        (corrupt_models / "config.json").write_bytes(flipped_cfg)
        pool_bad = EmbeddingWorkerPool(enabled=True, num_workers=1, model_dir=corrupt_models, worker_argv=worker_argv)
        app_bad = build_svc_embed_app(
            pool=pool_bad,
            internal_token="airgap-tok",
            host_env={"HF_HUB_OFFLINE": "1"},
            model_store=corrupt_store,
            model_s3_prefix=prefix,
            warm_on_startup=True,
        )
        async with app_bad.router.lifespan_context(app_bad):
            sr_bad = app_bad.state.model_sync_result
            assert sr_bad is not None and sr_bad.succeeded is False
            assert sr_bad.manifest_verified is False
            assert sr_bad.integrity_error is True
            assert "SHA-256 mismatch" in (sr_bad.warning or "")
            assert not (corrupt_models / "config.json").exists()
            assert pool_bad.workers_ready == 0

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_bad), base_url="http://test") as client:
                rz_bad = await client.get("/readyz")
                assert rz_bad.status_code == 503
                assert rz_bad.json()["ready"] is False
                assert rz_bad.json()["workers_ready"] == 0
                emb_bad = await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer airgap-tok"},
                    json={"texts": ["must fail"]},
                )
                assert emb_bad.status_code == 503
                assert pool_bad.workers_ready == 0

        # Also verify partial upload (no manifest) blocks /readyz and /v1/embed on app boot with HF_HUB_OFFLINE=1.
        pool_unman = EmbeddingWorkerPool(enabled=True, num_workers=1, model_dir=partial_models, worker_argv=worker_argv)
        app_unman = build_svc_embed_app(
            pool=pool_unman,
            internal_token="airgap-tok",
            host_env={"HF_HUB_OFFLINE": "1"},
            model_store=failing_store,
            model_s3_prefix=prefix,
            warm_on_startup=True,
        )
        async with (
            app_unman.router.lifespan_context(app_unman),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_unman), base_url="http://test") as client,
        ):
            assert (await client.get("/readyz")).status_code == 503
            assert (
                await client.post(
                    "/v1/embed",
                    headers={"Authorization": "Bearer airgap-tok"},
                    json={"texts": ["no manifest"]},
                )
            ).status_code == 503

    asyncio.run(_run())


def test_model_manifest_and_path_traversal_guards(tmp_path: Path) -> None:
    """Verify strict manifest schema validation, path traversal/symlink blocking, size caps, and corruption recovery."""
    valid_sha = "a" * 64
    for bad_path in (
        "../evil.onnx",
        "/etc/passwd",
        "onnx/../../escape.onnx",
        "onnx\\win.onnx",
        "C:/model.onnx",
        MODEL_MANIFEST_FILENAME,
        ".manifest.json",
        "onnx/.verify-123.part",
        "onnx/.s3-dl-abc",
        "onnx/.fs-tmp",
        "onnx/model.lock",
        "onnx//double.onnx",
    ):
        with pytest.raises((ModelIntegrityError, StorageError)):
            validate_manifest_rel_path(bad_path)
        with pytest.raises(ValidationError):
            ModelManifestFile(path=bad_path, size_bytes=1, sha256=valid_sha)

    with pytest.raises(ValidationError):
        ModelManifestFile(path="config.json", size_bytes=-1, sha256=valid_sha)
    with pytest.raises(ValidationError):
        ModelManifestFile(path="config.json", size_bytes=1, sha256="not-hex")
    with pytest.raises(ValidationError):
        ModelManifest(
            schema_version=1,
            model_id="m",
            variant="quantized",
            created_at="2027-01-01T00:00:00+00:00",
            files=[
                ModelManifestFile(path="config.json", size_bytes=1, sha256=valid_sha),
                ModelManifestFile(path="CONFIG.JSON", size_bytes=1, sha256=valid_sha),
            ],
        )

    async def _run() -> None:
        store_root = tmp_path / "store"
        store = FilesystemSnapshotStore(store_root)
        prefix = "models/m"

        # Invalid prefix fails closed with integrity_error=True.
        bad_prefix_res = await sync_model_cache_from_store(model_dir=tmp_path / "d0", s3_prefix="/", store=store)
        assert bad_prefix_res.succeeded is False
        assert bad_prefix_res.integrity_error is True

        # Malformed JSON, non-object JSON, schema-invalid manifest, oversized manifest.
        await store.put_object_bytes(f"{prefix}/{MODEL_MANIFEST_FILENAME}", b"{broken")
        with pytest.raises(ModelIntegrityError, match="not valid JSON"):
            await read_model_manifest(store, prefix)

        await store.put_object_bytes(f"{prefix}/{MODEL_MANIFEST_FILENAME}", b"[]")
        with pytest.raises(ModelIntegrityError, match="JSON object"):
            await read_model_manifest(store, prefix)

        await store.put_object_bytes(f"{prefix}/{MODEL_MANIFEST_FILENAME}", b'{"schema_version": 2}')
        with pytest.raises(ModelIntegrityError, match="failed validation"):
            await read_model_manifest(store, prefix)

        await store.put_object_bytes(f"{prefix}/{MODEL_MANIFEST_FILENAME}", b"x" * (MAX_MANIFEST_BYTES + 1))
        with pytest.raises(ModelIntegrityError, match="exceeds maximum size"):
            await read_model_manifest(store, prefix)

        # Streaming overflow (head_object lies about size) & disappearing object mid-stream.
        class _LyingHeadStore(FilesystemSnapshotStore):
            async def head_object(self, key: str) -> StoredObjectMeta | None:
                return StoredObjectMeta(key=key, size_bytes=10)

        lying_store = _LyingHeadStore(store_root)
        with pytest.raises(ModelIntegrityError, match="exceeded maximum size"):
            await read_model_manifest(lying_store, prefix)

        class _DisappearingStore(FilesystemSnapshotStore):
            async def head_object(self, key: str) -> StoredObjectMeta | None:
                return StoredObjectMeta(key=key, size_bytes=10)

            async def get_object_stream(self, key: str, *, chunk_size: int = 65536) -> Any:
                del key, chunk_size
                raise ObjectNotFoundError("gone")
                yield b""  # pragma: no cover

        with pytest.raises(ModelIntegrityError, match="disappeared"):
            await read_model_manifest(_DisappearingStore(store_root), prefix)

        # Remote missing file & remote size mismatch.
        src_dir = tmp_path / "src"
        files = _populate_harrier_dir(src_dir)
        await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=src_dir, store=store)

        missing_root = tmp_path / "store-missing"
        missing_store = FilesystemSnapshotStore(missing_root)
        await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=src_dir, store=missing_store)
        await missing_store.delete_object(f"{prefix}/tokenizer.json")
        res_missing = await sync_model_cache_from_store(
            model_dir=tmp_path / "out-missing", s3_prefix=prefix, store=missing_store, env={"HF_HUB_OFFLINE": "1"}
        )
        assert res_missing.integrity_error is True
        assert "missing from storage" in (res_missing.warning or "")

        size_root = tmp_path / "store-size"
        size_store = FilesystemSnapshotStore(size_root)
        await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=src_dir, store=size_store)
        await size_store.put_object_bytes(f"{prefix}/config.json", b"{}")
        res_size = await sync_model_cache_from_store(
            model_dir=tmp_path / "out-size", s3_prefix=prefix, store=size_store, env={"HF_HUB_OFFLINE": "1"}
        )
        assert res_size.integrity_error is True
        assert "size mismatch" in (res_size.warning or "")

        # Truncated download mid-stream & StorageError during download.
        class _TruncatingStore(FilesystemSnapshotStore):
            async def get_object_to_file(
                self, key: str, dest_path: Path, *, chunk_size: int = 65536
            ) -> StoredObjectMeta:
                del key, chunk_size
                dest_path.write_bytes(b"short")
                return StoredObjectMeta(key="x", size_bytes=5)

        res_trunc = await sync_model_cache_from_store(
            model_dir=tmp_path / "out-trunc",
            s3_prefix=prefix,
            store=_TruncatingStore(store_root),
            env={"HF_HUB_OFFLINE": "1"},
        )
        assert res_trunc.integrity_error is True
        assert "Downloaded size mismatch" in (res_trunc.warning or "")

        class _ErrorGetStore(FilesystemSnapshotStore):
            async def get_object_to_file(
                self, key: str, dest_path: Path, *, chunk_size: int = 65536
            ) -> StoredObjectMeta:
                del key, dest_path, chunk_size
                raise StorageError("mid-download disconnect")

        out_err_dir = tmp_path / "out-err"
        (out_err_dir / "config.json").parent.mkdir(parents=True, exist_ok=True)
        (out_err_dir / "config.json").write_bytes(b"bad")
        res_dl_err = await sync_model_cache_from_store(
            model_dir=out_err_dir,
            s3_prefix=prefix,
            store=_ErrorGetStore(store_root),
            env={"HF_HUB_OFFLINE": "1"},
        )
        assert res_dl_err.integrity_error is True
        assert not (out_err_dir / "config.json").exists()

        # Symlink target file, symlink manifest file, and directory-instead-of-file target are rejected.
        outside = tmp_path / "outside-secret.txt"
        outside.write_bytes(b"secret")
        sym_dir = tmp_path / "out-sym"
        sym_dir.mkdir()
        (sym_dir / "config.json").symlink_to(outside)
        res_sym = await sync_model_cache_from_store(
            model_dir=sym_dir, s3_prefix=prefix, store=store, env={"HF_HUB_OFFLINE": "1"}
        )
        assert res_sym.integrity_error is True
        assert "symlink" in (res_sym.warning or "").lower()

        dir_target = tmp_path / "out-dir"
        (dir_target / "config.json").mkdir(parents=True)
        res_dir = await sync_model_cache_from_store(
            model_dir=dir_target, s3_prefix=prefix, store=store, env={"HF_HUB_OFFLINE": "1"}
        )
        assert res_dir.integrity_error is True
        assert "not a regular file" in (res_dir.warning or "")

        sym_manifest_dir = tmp_path / "out-sym-manifest"
        sym_manifest_dir.mkdir()
        (sym_manifest_dir / MODEL_MANIFEST_FILENAME).symlink_to(outside)
        res_sym_m = await sync_model_cache_from_store(
            model_dir=sym_manifest_dir, s3_prefix=prefix, store=store, env={"HF_HUB_OFFLINE": "1"}
        )
        assert res_sym_m.integrity_error is True
        assert "symlink" in (res_sym_m.warning or "").lower()

        # Local corrupt cache file with matching size is repaired cleanly by re-downloading verified bytes from RustFS.
        heal_dir = tmp_path / "out-heal"
        heal_dir.mkdir()
        corrupt_same_len = b"X" * len(files["config.json"])
        (heal_dir / "config.json").write_bytes(corrupt_same_len)
        res_heal = await sync_model_cache_from_store(
            model_dir=heal_dir, s3_prefix=prefix, store=store, env={"HF_HUB_OFFLINE": "1"}
        )
        assert res_heal.succeeded is True
        assert res_heal.manifest_verified is True
        assert (heal_dir / "config.json").read_bytes() == files["config.json"]
        expected_sha = hashlib.sha256(files["config.json"]).hexdigest()
        manifest_obj = orjson.loads((heal_dir / MODEL_MANIFEST_FILENAME).read_bytes())
        cfg_entry = next(f for f in manifest_obj["files"] if f["path"] == "config.json")
        assert cfg_entry["sha256"] == expected_sha

    asyncio.run(_run())


def test_model_seed_eidos_cli_staging_and_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Cover fake eidos CLI invocation, secret-stripped env, re-seed triggers, validation errors, and CLI main()."""
    # Fake eidos CLI script verifying argv, secret stripping, and JSON output parsing.
    fake_eidos = tmp_path / "fake_eidos.py"
    captured_args = tmp_path / "captured.json"
    fake_eidos.write_text(
        f"""#!/usr/bin/env python3
import os, pathlib, sys, time, orjson
argv = sys.argv[1:]
mode = os.environ.get("FAKE_EIDOS_MODE", "ok")
pathlib.Path({str(captured_args)!r}).write_bytes(orjson.dumps({{
    "argv": argv,
    "env_keys": sorted(os.environ.keys()),
}}))
if mode == "fail":
    sys.stderr.write("download exploded\\n")
    raise SystemExit(2)
if mode == "bad_json":
    sys.stdout.write("not-json\\n")
    raise SystemExit(0)
if mode == "non_dict":
    sys.stdout.write("[]\\n")
    raise SystemExit(0)
if mode == "missing_dir":
    sys.stdout.write(orjson.dumps({{"model_dir": "/nonexistent/missing-model-dir"}}).decode() + "\\n")
    raise SystemExit(0)
if mode == "timeout":
    time.sleep(5)
eidos_dir = pathlib.Path(argv[argv.index("--path") + 1])
model_dir = eidos_dir / ".cache" / "models" / "harrier-oss-v1-0.6b"
(model_dir / "onnx").mkdir(parents=True, exist_ok=True)
(model_dir / "config.json").write_bytes(b'{{"ok":true}}')
(model_dir / "tokenizer.json").write_bytes(b'{{"vocab":{{}}}}')
(model_dir / "tokenizer_config.json").write_bytes(b'{{}}')
(model_dir / "onnx" / "model_quantized.onnx").write_bytes(b"graph")
(model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"weights")
payload = {{"model_id": "onnx-community/harrier-oss-v1-0.6b-ONNX", "revision": "rev-pinned"}}
if mode != "fallback_dir":
    payload["model_dir"] = str(model_dir)
sys.stdout.write(orjson.dumps(payload).decode() + "\\n")
""",
        encoding="utf-8",
    )
    fake_eidos.chmod(0o755)

    async def _run() -> None:
        store_root = tmp_path / "cli-store"
        store = FilesystemSnapshotStore(store_root)
        prefix = "models/harrier-cli"
        dirty_env = {
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "HOME": str(tmp_path),
            "HTTPS_PROXY": "http://proxy.internal:3128",
            "S3_SECRET_ACCESS_KEY": "secret-s3",
            "EMBED_INTERNAL_TOKEN": "secret-embed",
            "ADMIN_API_TOKEN": "secret-admin",
            "GITHUB_TOKEN": "secret-gh",
        }

        # Staging dir provided + secret stripping verified.
        res = await seed_model_to_store(
            s3_prefix=prefix,
            variant="quantized",
            staging_dir=tmp_path / "staging",
            eidos_binary=str(fake_eidos),
            store=store,
            env=dirty_env,
        )
        assert res.action == "seeded"
        assert res.manifest.revision == "rev-pinned"
        cap = orjson.loads(captured_args.read_bytes())
        assert cap["argv"][:5] == ["index", "semantic", "setup", "--model", "quantized"]
        assert "--json" in cap["argv"]
        env_keys = set(cap["env_keys"])
        assert "EIDOS_NO_UPDATE_CHECK" in env_keys
        assert "HTTPS_PROXY" in env_keys
        for secret in ("S3_SECRET_ACCESS_KEY", "EMBED_INTERNAL_TOKEN", "ADMIN_API_TOKEN", "GITHUB_TOKEN"):
            assert secret not in env_keys

        # Auto TemporaryDirectory + fallback model_dir path + --force flag.
        fallback_wrapper = tmp_path / "eidos_fallback_dir.sh"
        fallback_wrapper.write_text(
            f'#!/bin/sh\nFAKE_EIDOS_MODE=fallback_dir exec {sys.executable} {fake_eidos} "$@"\n',
            encoding="utf-8",
        )
        fallback_wrapper.chmod(0o755)
        res_tmp = await seed_model_to_store(
            s3_prefix=prefix,
            variant="quantized",
            eidos_binary=str(fallback_wrapper),
            force=True,
            store=store,
            env=dirty_env,
        )
        assert res_tmp.action == "seeded"
        cap_force = orjson.loads(captured_args.read_bytes())
        assert "--force" in cap_force["argv"]

        # Re-seed triggers: corrupt manifest, wrong variant, wrong model_id, wrong revision, incomplete remote objects.
        await store.put_object_bytes(f"{prefix}/{MODEL_MANIFEST_FILENAME}", b"{bad")
        assert (
            await seed_model_to_store(
                s3_prefix=prefix, variant="quantized", eidos_binary=str(fake_eidos), store=store, env=dirty_env
            )
        ).action == "seeded"

        src_fp16 = tmp_path / "src-fp16"
        _populate_harrier_dir(src_fp16, variant="fp16")
        assert (
            await seed_model_to_store(s3_prefix=prefix, variant="fp16", local_dir=src_fp16, store=store)
        ).action == "seeded"

        assert (
            await seed_model_to_store(
                s3_prefix=prefix, variant="fp16", model_id="custom/id", local_dir=src_fp16, store=store
            )
        ).action == "seeded"

        assert (
            await seed_model_to_store(
                s3_prefix=prefix,
                variant="fp16",
                model_id="custom/id",
                revision="rev-2",
                local_dir=src_fp16,
                store=store,
            )
        ).action == "seeded"

        await store.delete_object(f"{prefix}/tokenizer.json")
        assert (
            await seed_model_to_store(
                s3_prefix=prefix,
                variant="fp16",
                model_id="custom/id",
                revision="rev-2",
                local_dir=src_fp16,
                store=store,
            )
        ).action == "seeded"

        # Validation errors.
        with pytest.raises(ValueError, match="timeout_seconds"):
            await seed_model_to_store(s3_prefix=prefix, timeout_seconds=0, store=store)
        with pytest.raises(ValueError, match="Unsupported variant"):
            await seed_model_to_store(s3_prefix=prefix, variant="int4", store=store)
        with pytest.raises(ModelSeedError, match="Invalid S3 model prefix"):
            await seed_model_to_store(s3_prefix="/", store=store)
        with pytest.raises(ModelSeedError, match="Failed to initialize SnapshotStore"):
            await seed_model_to_store(
                s3_prefix=prefix,
                env={"STORAGE_BACKEND": "s3", "S3_ENDPOINT_URL": "http://rustfs:9000"},
            )
        with pytest.raises(ModelSeedError, match="does not exist"):
            await seed_model_to_store(s3_prefix=prefix, local_dir=tmp_path / "nope", force=True, store=store)

        empty_dir = tmp_path / "empty-model"
        empty_dir.mkdir()
        with pytest.raises(ModelSeedError, match="no seedable artifacts"):
            await seed_model_to_store(s3_prefix=prefix, local_dir=empty_dir, force=True, store=store)

        no_meta = tmp_path / "no-meta"
        no_meta.mkdir()
        (no_meta / "model.onnx").write_bytes(b"x")
        with pytest.raises(ModelSeedError, match="missing required metadata"):
            await seed_model_to_store(s3_prefix=prefix, local_dir=no_meta, force=True, store=store)

        no_onnx = tmp_path / "no-onnx"
        no_onnx.mkdir()
        (no_onnx / "config.json").write_bytes(b"{}")
        (no_onnx / "tokenizer.json").write_bytes(b"{}")
        with pytest.raises(ModelSeedError, match=r"no '\.onnx'"):
            await seed_model_to_store(s3_prefix=prefix, local_dir=no_onnx, force=True, store=store)

        sym_file_dir = tmp_path / "sym-file-dir"
        _populate_harrier_dir(sym_file_dir)
        outside = tmp_path / "ext.bin"
        outside.write_bytes(b"x")
        (sym_file_dir / "leak.bin").symlink_to(outside)
        with pytest.raises(ModelSeedError, match="symlink file"):
            await seed_model_to_store(s3_prefix=prefix, local_dir=sym_file_dir, force=True, store=store)

        sym_sub_dir = tmp_path / "sym-sub-dir"
        _populate_harrier_dir(sym_sub_dir)
        (sym_sub_dir / "sub").symlink_to(empty_dir)
        with pytest.raises(ModelSeedError, match="symlink directory"):
            await seed_model_to_store(s3_prefix=prefix, local_dir=sym_sub_dir, force=True, store=store)

        # CLI subprocess failures: missing binary, non-zero exit, bad JSON, non-dict JSON, missing dir, timeout.
        with pytest.raises(ModelSeedError, match="Failed to invoke"):
            await seed_model_to_store(
                s3_prefix=prefix, eidos_binary="/nonexistent/eidos", force=True, store=store, env=dirty_env
            )

        for mode, match_text in (
            ("fail", "failed \\(exit 2\\)"),
            ("bad_json", "invalid JSON"),
            ("non_dict", "non-object JSON"),
            ("missing_dir", "does not exist"),
            ("timeout", "timed out"),
        ):
            wrapper = tmp_path / f"eidos_{mode}.sh"
            wrapper.write_text(
                f'#!/bin/sh\nFAKE_EIDOS_MODE={mode} exec {sys.executable} {fake_eidos} "$@"\n',
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
            with pytest.raises(ModelSeedError, match=match_text):
                await seed_model_to_store(
                    s3_prefix=prefix,
                    eidos_binary=str(wrapper),
                    force=True,
                    timeout_seconds=0.3 if mode == "timeout" else 10.0,
                    store=store,
                    env=dirty_env,
                )

    asyncio.run(_run())

    # CLI main() with env-driven filesystem store + --local-dir + idempotent re-run + missing prefix error.
    cli_store_dir = tmp_path / "main-store"
    local_model_dir = tmp_path / "main-local"
    _populate_harrier_dir(local_model_dir)
    monkeypatch.setenv("STORAGE_BACKEND", "filesystem")
    monkeypatch.setenv("SNAPSHOT_LOCAL_DIR", str(cli_store_dir))
    monkeypatch.setenv("EMBED_MODEL_S3_PREFIX", "models/main-test")
    monkeypatch.setenv("EMBED_SEED_LOCAL_DIR", str(local_model_dir))

    model_seed_main([])
    out1 = orjson.loads(capsys.readouterr().out)
    assert out1["action"] == "seeded"
    assert out1["files_uploaded"] == 5

    model_seed_main([])
    out2 = orjson.loads(capsys.readouterr().out)
    assert out2["action"] == "skipped"
    assert out2["files_uploaded"] == 0

    monkeypatch.delenv("EMBED_MODEL_S3_PREFIX", raising=False)
    with pytest.raises(SystemExit) as exc_missing:
        model_seed_main([])
    assert exc_missing.value.code == 1

    help_proc = subprocess.run(
        [sys.executable, "-m", "svc_embed.services.model_seed", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0, help_proc.stderr
    assert "--local-dir" in help_proc.stdout and "--force" in help_proc.stdout


def test_post_manifest_errors_fail_closed_and_fifo_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify post-manifest list_objects StorageError and OSError fail closed (integrity_error=True, /readyz=503)."""
    src_dir = tmp_path / "src"
    _populate_harrier_dir(src_dir)
    store_root = tmp_path / "store"
    store = FilesystemSnapshotStore(store_root)
    prefix = "models/post-manifest"
    asyncio.run(seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=src_dir, store=store))

    # Reject non-regular files (FIFO) in --local-dir without hanging.
    fifo_dir = tmp_path / "fifo-src"
    _populate_harrier_dir(fifo_dir)
    os.mkfifo(fifo_dir / "pipe.bin")
    with pytest.raises(ModelSeedError, match="non-regular file"):
        asyncio.run(seed_model_to_store(s3_prefix=prefix, local_dir=fifo_dir, force=True, store=store))

    worker_argv = _write_fake_embed_worker(tmp_path / "worker.py")

    async def _run() -> None:
        # 1. Pre-manifest StorageError on head_object remains fail-open (integrity_error=False).
        class _HeadFailStore(FilesystemSnapshotStore):
            async def head_object(self, key: str) -> StoredObjectMeta | None:
                del key
                raise StorageError("RustFS transiently down")

        res_pre = await sync_model_cache_from_store(
            model_dir=tmp_path / "out-pre",
            s3_prefix=prefix,
            store=_HeadFailStore(store_root),
            env={"HF_HUB_OFFLINE": "1"},
        )
        assert res_pre.attempted is True
        assert res_pre.succeeded is False
        assert res_pre.integrity_error is False
        assert "RustFS transiently down" in (res_pre.warning or "")

        # 2. Post-manifest list_objects StorageError fails closed (integrity_error=True, /readyz=503, /v1/embed=503).
        class _ListFailStore(FilesystemSnapshotStore):
            async def list_objects(self, prefix: str = "") -> list[StoredObjectMeta]:
                del prefix
                raise StorageError("RustFS 500 during list")

        pool_list = EmbeddingWorkerPool(
            enabled=True, num_workers=1, model_dir=tmp_path / "out-list", worker_argv=worker_argv
        )
        app_list = build_svc_embed_app(
            pool=pool_list,
            internal_token="tok",
            host_env={"HF_HUB_OFFLINE": "1"},
            model_store=_ListFailStore(store_root),
            model_s3_prefix=prefix,
            warm_on_startup=True,
        )
        async with (
            app_list.router.lifespan_context(app_list),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_list), base_url="http://test") as client,
        ):
            sr = app_list.state.model_sync_result
            assert sr is not None and sr.succeeded is False
            assert sr.integrity_error is True
            assert "RustFS 500 during list" in (sr.warning or "")
            assert pool_list.workers_ready == 0
            assert (await client.get("/readyz")).status_code == 503
            assert (
                await client.post("/v1/embed", headers={"Authorization": "Bearer tok"}, json={"texts": ["x"]})
            ).status_code == 503

        # 3. Post-manifest OSError (e.g. disk full on manifest write) fails closed (integrity_error=True, /readyz=503).
        def _boom_write(dest: Path, data: bytes) -> None:
            del dest, data
            raise OSError("No space left on device")

        monkeypatch.setattr("svc_embed.services.model_sync._write_bytes_atomically", _boom_write)
        pool_os = EmbeddingWorkerPool(
            enabled=True, num_workers=1, model_dir=tmp_path / "out-os", worker_argv=worker_argv
        )
        app_os = build_svc_embed_app(
            pool=pool_os,
            internal_token="tok",
            host_env={"HF_HUB_OFFLINE": "1"},
            model_store=store,
            model_s3_prefix=prefix,
            warm_on_startup=True,
        )
        async with (
            app_os.router.lifespan_context(app_os),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_os), base_url="http://test") as client,
        ):
            sr_os = app_os.state.model_sync_result
            assert sr_os is not None and sr_os.succeeded is False
            assert sr_os.integrity_error is True
            assert "No space left on device" in (sr_os.warning or "")
            assert pool_os.workers_ready == 0
            assert (await client.get("/readyz")).status_code == 503
            assert (
                await client.post("/v1/embed", headers={"Authorization": "Bearer tok"}, json={"texts": ["x"]})
            ).status_code == 503

    asyncio.run(_run())
