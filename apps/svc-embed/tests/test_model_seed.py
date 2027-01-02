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
    if variant == "fp32":
        files[f"{onnx_name}_data_1"] = b"onnx-weights-part1-0123456789abcdef"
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

        # 5. Partial upload (no manifest) under HF_HUB_OFFLINE=1 enters awaiting_seed=True (fail-closed, retryable).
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
        assert sync_partial.awaiting_seed is True
        assert sync_partial.integrity_error is False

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
            await asyncio.wait_for(app_ok.state.startup_ready_event.wait(), timeout=10.0)
            sr = app_ok.state.model_sync_result
            assert sr is not None and sr.succeeded is True
            assert sr.manifest_verified is True
            assert sr.integrity_error is False
            assert sr.awaiting_seed is False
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
        #    worker pool is NOT warmed, /readyz returns 503, /v1/embed returns 503,
        #    temp files are cleaned up, and pre-existing local cache is left untouched (never torn).
        corrupt_root = tmp_path / "rustfs-corrupt"
        corrupt_store = FilesystemSnapshotStore(corrupt_root)
        await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=src_dir, store=corrupt_store)
        orig_cfg = expected_files["config.json"]
        flipped_cfg = bytes([orig_cfg[0] ^ 0xFF]) + orig_cfg[1:]
        assert len(flipped_cfg) == len(orig_cfg)
        await corrupt_store.put_object_bytes(f"{prefix}/config.json", flipped_cfg)

        corrupt_models = tmp_path / "models-corrupt"
        (corrupt_models / "config.json").parent.mkdir(parents=True, exist_ok=True)
        (corrupt_models / "config.json").write_bytes(b"preexisting-local-bytes")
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
            await asyncio.wait_for(app_bad.state.startup_ready_event.wait(), timeout=10.0)
            sr_bad = app_bad.state.model_sync_result
            assert sr_bad is not None and sr_bad.succeeded is False
            assert sr_bad.manifest_verified is False
            assert sr_bad.integrity_error is True
            assert sr_bad.awaiting_seed is False
            assert "SHA-256 mismatch" in (sr_bad.warning or "")
            assert (corrupt_models / "config.json").read_bytes() == b"preexisting-local-bytes"
            assert not list(corrupt_models.rglob(".verify-*"))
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
            await asyncio.wait_for(app_unman.state.startup_ready_event.wait(), timeout=10.0)
            assert app_unman.state.model_sync_result is not None
            assert app_unman.state.model_sync_result.awaiting_seed is True
            assert (await client.get("/readyz")).status_code == 503
            emb_unman = await client.post(
                "/v1/embed",
                headers={"Authorization": "Bearer airgap-tok"},
                json={"texts": ["no manifest"]},
            )
            assert emb_unman.status_code == 503
            assert "not yet seeded" in emb_unman.json()["error"]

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
        (out_err_dir / "config.json").write_bytes(b"preserved-existing")
        res_dl_err = await sync_model_cache_from_store(
            model_dir=out_err_dir,
            s3_prefix=prefix,
            store=_ErrorGetStore(store_root),
            env={"HF_HUB_OFFLINE": "1"},
        )
        assert res_dl_err.succeeded is False
        assert res_dl_err.integrity_error is False
        assert res_dl_err.awaiting_seed is True
        assert "Transient model sync error" in (res_dl_err.warning or "")
        assert (out_err_dir / "config.json").read_bytes() == b"preserved-existing"
        assert not list(out_err_dir.rglob(".verify-*"))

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


def test_model_seed_direct_download_staging_and_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Cover direct httpx Harrier artifact download, re-seed triggers, validation errors, and CLI main()."""
    from svc_embed.services.harrier import HARRIER_MODEL_ID, HarrierArtifactError

    async def _run() -> None:
        store_root = tmp_path / "cli-store"
        store = FilesystemSnapshotStore(store_root)
        prefix = "models/harrier-cli"
        download_calls: list[dict[str, Any]] = []

        def _fake_download(
            target_dir: Path,
            *,
            variant: str = "quantized",
            force: bool = False,
            base_url: str | None = None,
            timeout_seconds: float = 1800.0,
        ) -> tuple[Path, str, str | None, frozenset[str]]:
            download_calls.append(
                {
                    "target_dir": target_dir,
                    "variant": variant,
                    "force": force,
                    "base_url": base_url,
                    "timeout_seconds": timeout_seconds,
                }
            )
            mode = os.environ.get("FAKE_DL_MODE", "ok")
            if mode == "fail":
                raise HarrierArtifactError("download exploded")
            model_dir = Path(target_dir).resolve()
            (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
            onnx_name = {
                "quantized": "onnx/model_quantized.onnx",
                "fp16": "onnx/model_fp16.onnx",
                "fp32": "onnx/model.onnx",
            }[variant]
            rel_files = {
                "config.json": b'{"ok":true}',
                "tokenizer.json": b'{"vocab":{}}',
                "tokenizer_config.json": b"{}",
                onnx_name: b"graph",
                f"{onnx_name}_data": b"weights",
            }
            for rel, content in rel_files.items():
                dest = model_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
            # Plant stale files to confirm allowed_rel_paths filtering works.
            (model_dir / "onnx" / "model_quantized.pruned.onnx").write_bytes(b"pruned-junk")
            return model_dir, HARRIER_MODEL_ID, "rev-pinned", frozenset(rel_files.keys())

        monkeypatch.setattr("svc_embed.services.model_seed.download_harrier_artifacts", _fake_download)

        # Staging dir provided + variant subdirectory isolation + allowed_rel_paths filtering.
        res = await seed_model_to_store(
            s3_prefix=prefix,
            variant="quantized",
            staging_dir=tmp_path / "staging",
            base_url="https://mirror.example/harrier",
            store=store,
        )
        assert res.action == "seeded"
        assert res.manifest.revision == "rev-pinned"
        assert res.manifest.model_id == HARRIER_MODEL_ID
        assert {entry.path for entry in res.manifest.files} == {
            "config.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "onnx/model_quantized.onnx",
            "onnx/model_quantized.onnx_data",
        }
        assert download_calls[-1]["target_dir"] == (tmp_path / "staging").resolve() / "quantized"
        assert download_calls[-1]["base_url"] == "https://mirror.example/harrier"

        # Auto TemporaryDirectory + --force flag.
        res_tmp = await seed_model_to_store(
            s3_prefix=prefix,
            variant="quantized",
            force=True,
            store=store,
        )
        assert res_tmp.action == "seeded"
        assert download_calls[-1]["force"] is True

        # Re-seed triggers: corrupt manifest, wrong variant, wrong model_id, wrong revision, incomplete remote objects.
        await store.put_object_bytes(f"{prefix}/{MODEL_MANIFEST_FILENAME}", b"{bad")
        assert (await seed_model_to_store(s3_prefix=prefix, variant="quantized", store=store)).action == "seeded"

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

        # Download error surfaces as ModelSeedError.
        monkeypatch.setenv("FAKE_DL_MODE", "fail")
        with pytest.raises(ModelSeedError, match="download exploded"):
            await seed_model_to_store(s3_prefix=prefix, variant="quantized", force=True, store=store)
        monkeypatch.delenv("FAKE_DL_MODE", raising=False)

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
    """Verify post-manifest list_objects StorageError and OSError stay fail-closed and retryable (not latched -1)."""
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
        # 1. Pre-manifest StorageError on head_object under HF_HUB_OFFLINE=1 sets awaiting_seed=True (integrity_error=False).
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
        assert res_pre.awaiting_seed is True
        assert "RustFS transiently down" in (res_pre.warning or "")

        # 2. Post-manifest list_objects StorageError fails closed AND stays retryable (integrity_error=False, awaiting_seed=True).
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
            await asyncio.wait_for(app_list.state.startup_ready_event.wait(), timeout=10.0)
            sr = app_list.state.model_sync_result
            assert sr is not None and sr.succeeded is False
            assert sr.integrity_error is False
            assert sr.awaiting_seed is True
            assert "RustFS 500 during list" in (sr.warning or "")
            assert pool_list.workers_ready == 0
            assert (await client.get("/readyz")).status_code == 503
            assert (
                await client.post("/v1/embed", headers={"Authorization": "Bearer tok"}, json={"texts": ["x"]})
            ).status_code == 503

        # 3. Post-manifest OSError (e.g. disk full on manifest write) fails closed AND stays retryable (not latched -1).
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
            await asyncio.wait_for(app_os.state.startup_ready_event.wait(), timeout=10.0)
            sr_os = app_os.state.model_sync_result
            assert sr_os is not None and sr_os.succeeded is False
            assert sr_os.integrity_error is False
            assert sr_os.awaiting_seed is True
            assert "No space left on device" in (sr_os.warning or "")
            assert pool_os.workers_ready == 0
            assert (await client.get("/readyz")).status_code == 503
            assert (
                await client.post("/v1/embed", headers={"Authorization": "Bearer tok"}, json={"texts": ["x"]})
            ).status_code == 503

    asyncio.run(_run())


def test_embed_disabled_skips_sync_and_awaiting_seed_auto_recovers(tmp_path: Path) -> None:
    """Verify EMBED_ENABLED=false skips model sync completely, awaiting_seed auto-recovers 503->200, and corruption latches 503."""
    worker_argv = _write_fake_embed_worker(tmp_path / "worker.py", echo_offline=True)
    src_dir = tmp_path / "src"
    _populate_harrier_dir(src_dir, variant="quantized")
    prefix = "models/harrier-oss-v1-0.6b/quantized"

    async def _run() -> None:
        # 1. EMBED_ENABLED=false skips sync_model_cache_from_store completely (never touches store, /readyz=200).
        class _FailIfTouchedStore(FilesystemSnapshotStore):
            async def head_object(self, key: str) -> StoredObjectMeta | None:
                raise AssertionError(f"Store must not be contacted when EMBED_ENABLED=false (got {key!r})")

        pool_disabled = EmbeddingWorkerPool(
            enabled=False, num_workers=1, model_dir=tmp_path / "m-disabled", worker_argv=worker_argv
        )
        app_disabled = build_svc_embed_app(
            pool=pool_disabled,
            internal_token="tok",
            host_env={"HF_HUB_OFFLINE": "1", "EIDOS_SEMANTIC_VARIANT": "quantized"},
            model_store=_FailIfTouchedStore(tmp_path / "untouched-store"),
            model_s3_prefix=prefix,
            warm_on_startup=True,
        )
        async with (
            app_disabled.router.lifespan_context(app_disabled),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_disabled), base_url="http://test") as client,
        ):
            sr = app_disabled.state.model_sync_result
            assert sr is not None
            assert sr.attempted is False
            assert sr.succeeded is True
            assert sr.awaiting_seed is False
            assert sr.integrity_error is False
            rz = await client.get("/readyz")
            assert rz.status_code == 200
            assert rz.json()["enabled"] is False
            assert rz.json()["ready"] is True
            assert "svc_embed_model_sync_status 1\n" in (await client.get("/metrics")).text

        # 2. Fresh-apply race: svc-embed boots before model-seed publishes manifest -> /readyz=503, then auto-recovers -> 200!
        store_race = FilesystemSnapshotStore(tmp_path / "race-store")
        models_race = tmp_path / "models-race"
        pool_race = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            model_dir=models_race,
            variant="quantized",
            worker_argv=worker_argv,
            host_env={"HF_HUB_OFFLINE": "1"},
        )
        app_race = build_svc_embed_app(
            pool=pool_race,
            internal_token="tok",
            host_env={"HF_HUB_OFFLINE": "1", "EIDOS_SEMANTIC_VARIANT": "quantized"},
            model_store=store_race,
            model_s3_prefix=prefix,
            model_sync_retry_seconds=0.05,
            warm_on_startup=True,
        )
        async with (
            app_race.router.lifespan_context(app_race),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_race), base_url="http://test") as client,
        ):
            await asyncio.wait_for(app_race.state.startup_ready_event.wait(), timeout=10.0)
            assert app_race.state.model_sync_result is not None
            assert app_race.state.model_sync_result.awaiting_seed is True
            assert app_race.state.model_sync_result.integrity_error is False
            assert pool_race.workers_ready == 0
            assert (await client.get("/readyz")).status_code == 503
            assert "svc_embed_model_sync_status 0\n" in (await client.get("/metrics")).text
            assert (
                await client.post("/v1/embed", headers={"Authorization": "Bearer tok"}, json={"texts": ["wait"]})
            ).status_code == 503

            # Seed completes in RustFS while svc-embed is already running.
            await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=src_dir, store=store_race)

            recovered = False
            for _ in range(80):
                rz = await client.get("/readyz")
                if rz.status_code == 200 and rz.json()["workers_ready"] == 1:
                    recovered = True
                    break
                await asyncio.sleep(0.05)
            assert recovered, "svc-embed failed to auto-recover /readyz 503->200 after model-seed completed"
            assert app_race.state.model_sync_result.manifest_verified is True
            assert app_race.state.model_sync_result.awaiting_seed is False
            assert "svc_embed_model_sync_status 1\n" in (await client.get("/metrics")).text
            emb = await client.post("/v1/embed", headers={"Authorization": "Bearer tok"}, json={"texts": ["ready now"]})
            assert emb.status_code == 200

        # 3. Pre-manifest transient StorageError (RustFS booting) also auto-recovers once RustFS is reachable & seeded.
        class _BootingStore(FilesystemSnapshotStore):
            def __init__(self, root_dir: Path) -> None:
                super().__init__(root_dir)
                self.booted = False

            async def head_object(self, key: str) -> StoredObjectMeta | None:
                if not self.booted:
                    raise StorageError("Connection refused: RustFS booting")
                return await super().head_object(key)

        booting_store = _BootingStore(tmp_path / "booting-store")
        booting_store.booted = True
        await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=src_dir, store=booting_store)
        booting_store.booted = False
        pool_boot = EmbeddingWorkerPool(
            enabled=True,
            num_workers=1,
            model_dir=tmp_path / "models-boot",
            variant="quantized",
            worker_argv=worker_argv,
        )
        app_boot = build_svc_embed_app(
            pool=pool_boot,
            internal_token="tok",
            host_env={"HF_HUB_OFFLINE": "1"},
            model_store=booting_store,
            model_s3_prefix=prefix,
            model_sync_retry_seconds=0.05,
            warm_on_startup=True,
        )
        async with (
            app_boot.router.lifespan_context(app_boot),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_boot), base_url="http://test") as client,
        ):
            await asyncio.wait_for(app_boot.state.startup_ready_event.wait(), timeout=10.0)
            assert app_boot.state.model_sync_result.awaiting_seed is True
            assert (await client.get("/readyz")).status_code == 503
            assert "svc_embed_model_sync_status 0\n" in (await client.get("/metrics")).text
            booting_store.booted = True
            recovered_boot = False
            for _ in range(80):
                if (await client.get("/readyz")).status_code == 200:
                    recovered_boot = True
                    break
                await asyncio.sleep(0.05)
            assert recovered_boot
            assert "svc_embed_model_sync_status 1\n" in (await client.get("/metrics")).text

        # 4. Corrupt manifest appearing during background retry latches integrity_error=True permanently (no worker start).
        corrupt_retry_store = FilesystemSnapshotStore(tmp_path / "corrupt-retry-store")
        pool_cr = EmbeddingWorkerPool(
            enabled=True, num_workers=1, model_dir=tmp_path / "models-cr", variant="quantized", worker_argv=worker_argv
        )
        app_cr = build_svc_embed_app(
            pool=pool_cr,
            internal_token="tok",
            host_env={"HF_HUB_OFFLINE": "1"},
            model_store=corrupt_retry_store,
            model_s3_prefix=prefix,
            model_sync_retry_seconds=0.05,
            warm_on_startup=True,
        )
        async with (
            app_cr.router.lifespan_context(app_cr),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_cr), base_url="http://test") as client,
        ):
            await asyncio.wait_for(app_cr.state.startup_ready_event.wait(), timeout=10.0)
            assert app_cr.state.model_sync_result.awaiting_seed is True
            await corrupt_retry_store.put_object_bytes(f"{prefix}/{MODEL_MANIFEST_FILENAME}", b"{corrupt")
            latched = False
            for _ in range(60):
                sr_cr = app_cr.state.model_sync_result
                if sr_cr is not None and sr_cr.integrity_error:
                    latched = True
                    break
                await asyncio.sleep(0.03)
            assert latched
            assert app_cr.state.model_sync_result.awaiting_seed is False
            assert pool_cr.workers_ready == 0
            assert (await client.get("/readyz")).status_code == 503
            assert "svc_embed_model_sync_status -1\n" in (await client.get("/metrics")).text
            emb_cr = await client.post("/v1/embed", headers={"Authorization": "Bearer tok"}, json={"texts": ["x"]})
            assert emb_cr.status_code == 503
            assert "integrity verification failed" in emb_cr.json()["error"]

        # 5. Invalid model_sync_retry_seconds rejected cleanly.
        with pytest.raises(ValueError, match="model_sync_retry_seconds"):
            build_svc_embed_app(model_sync_retry_seconds=0)
        with pytest.raises(ValueError, match="EMBED_MODEL_SYNC_RETRY_SECONDS"):
            build_svc_embed_app(host_env={"EMBED_MODEL_SYNC_RETRY_SECONDS": "nan"})

        # 6. Unattempted failed sync (prefix set without S3 env) reports status gauge 0.0 (degraded), never 1.0.
        from svc_embed.api.app import _compute_model_sync_status
        from svc_embed.services.model_sync import ModelSyncResult

        assert (
            _compute_model_sync_status(enabled=True, sync_result=ModelSyncResult(attempted=False, succeeded=False))
            == 0.0
        )
        assert (
            _compute_model_sync_status(enabled=True, sync_result=ModelSyncResult(attempted=False, succeeded=True))
            == 1.0
        )
        assert (
            _compute_model_sync_status(enabled=False, sync_result=ModelSyncResult(attempted=False, succeeded=False))
            == 1.0
        )

    asyncio.run(_run())


def test_atomic_mid_sync_preserves_v1_cache_variant_mismatch_stale_pruning_and_prefix_isolation(
    tmp_path: Path,
) -> None:
    """Verify atomic multi-file staging preserves v1 cache on mid-sync failure, rejects variant mismatch, prunes stale files, and isolates unmanifested prefixes."""
    prefix = "models/harrier"

    async def _run() -> None:
        # 1. Seed v1 and sync into local cache.
        v1_src = tmp_path / "v1-src"
        v1_files = _populate_harrier_dir(v1_src, variant="quantized")
        store = FilesystemSnapshotStore(tmp_path / "store")
        await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=v1_src, store=store)

        models_dir = tmp_path / "models-cache"
        # Plant stale files (.manifest.json, *.pruned.onnx, old fp16 weights, obsolete dir) before sync.
        (models_dir / "onnx").mkdir(parents=True, exist_ok=True)
        (models_dir / ".manifest.json").write_bytes(b'{"eidos_sidecar": true}')
        (models_dir / "onnx" / "model_quantized.pruned.onnx").write_bytes(b"stale-pruned")
        (models_dir / "onnx" / "model_fp16.onnx_data").write_bytes(b"stale-fp16-weights")
        (models_dir / "obsolete" / "junk.bin").parent.mkdir(parents=True, exist_ok=True)
        (models_dir / "obsolete" / "junk.bin").write_bytes(b"junk")

        res_v1 = await sync_model_cache_from_store(
            model_dir=models_dir,
            s3_prefix=prefix,
            store=store,
            env={"HF_HUB_OFFLINE": "1", "EIDOS_SEMANTIC_VARIANT": "quantized"},
        )
        assert res_v1.succeeded is True
        assert res_v1.manifest_verified is True
        # Stale local files and obsolete directory must be pruned after atomic commit.
        assert not (models_dir / ".manifest.json").exists()
        assert not (models_dir / "onnx" / "model_quantized.pruned.onnx").exists()
        assert not (models_dir / "onnx" / "model_fp16.onnx_data").exists()
        assert not (models_dir / "obsolete").exists()
        v1_manifest_bytes = (models_dir / MODEL_MANIFEST_FILENAME).read_bytes()

        # 2. Publish v2 where config.json changes cleanly, but onnx/model_quantized.onnx is corrupted after manifest write.
        v2_src = tmp_path / "v2-src"
        _populate_harrier_dir(
            v2_src,
            variant="quantized",
            extra={
                "config.json": b'{"architectures":["Qwen3Model"],"hidden_size":2048,"ver":2}',
                "onnx/model_quantized.onnx": b"onnx-graph-bytes-v2-valid",
            },
        )
        await seed_model_to_store(s3_prefix=prefix, variant="quantized", local_dir=v2_src, force=True, store=store)
        orig_v2_onnx = (v2_src / "onnx" / "model_quantized.onnx").read_bytes()
        corrupt_v2_onnx = bytes([orig_v2_onnx[0] ^ 0xFF]) + orig_v2_onnx[1:]
        await store.put_object_bytes(f"{prefix}/onnx/model_quantized.onnx", corrupt_v2_onnx)

        # Mid-sync failure on file #2 must NOT overwrite config.json from v1 or leave temp files behind!
        res_v2_fail = await sync_model_cache_from_store(
            model_dir=models_dir,
            s3_prefix=prefix,
            store=store,
            env={"HF_HUB_OFFLINE": "1", "EIDOS_SEMANTIC_VARIANT": "quantized"},
        )
        assert res_v2_fail.succeeded is False
        assert res_v2_fail.integrity_error is True
        assert "SHA-256 mismatch" in (res_v2_fail.warning or "")
        assert not list(models_dir.rglob(".verify-*"))
        for rel, content in v1_files.items():
            assert (models_dir / rel).read_bytes() == content, f"v1 cache file {rel} was torn on failed v2 sync!"
        assert (models_dir / MODEL_MANIFEST_FILENAME).read_bytes() == v1_manifest_bytes

        # 3. Variant mismatch fails closed (integrity_error=True) both via expected_variant arg and EIDOS_SEMANTIC_VARIANT env.
        fp16_src = tmp_path / "fp16-src"
        _populate_harrier_dir(fp16_src, variant="fp16")
        fp16_store = FilesystemSnapshotStore(tmp_path / "fp16-store")
        await seed_model_to_store(s3_prefix=prefix, variant="fp16", local_dir=fp16_src, store=fp16_store)

        res_mismatch_env = await sync_model_cache_from_store(
            model_dir=tmp_path / "out-mismatch-env",
            s3_prefix=prefix,
            store=fp16_store,
            env={"HF_HUB_OFFLINE": "1", "EIDOS_SEMANTIC_VARIANT": "quantized"},
        )
        assert res_mismatch_env.succeeded is False
        assert res_mismatch_env.integrity_error is True
        assert "does not match expected" in (res_mismatch_env.warning or "")

        res_mismatch_arg = await sync_model_cache_from_store(
            model_dir=tmp_path / "out-mismatch-arg",
            s3_prefix=prefix,
            store=fp16_store,
            env={"HF_HUB_OFFLINE": "1"},
            expected_variant="fp32",
        )
        assert res_mismatch_arg.succeeded is False
        assert res_mismatch_arg.integrity_error is True
        assert "does not match expected" in (res_mismatch_arg.warning or "")

        # 4. Unmanifested fallback (HF_HUB_OFFLINE != 1) appends trailing slash so sibling prefix cannot leak.
        unman_store = FilesystemSnapshotStore(tmp_path / "unman-store")
        await unman_store.put_object_bytes("models/harrier/config.json", b'{"ok":true}')
        await unman_store.put_object_bytes("models/harrier-other/leak.bin", b"must-not-leak")
        unman_out = tmp_path / "unman-out"
        res_unman = await sync_model_cache_from_store(
            model_dir=unman_out,
            s3_prefix="models/harrier",
            store=unman_store,
            env={},
        )
        assert res_unman.succeeded is True
        assert res_unman.files_downloaded == 1
        assert (unman_out / "config.json").is_file()
        assert not (unman_out / "leak.bin").exists()
        assert not list(unman_out.rglob("*leak*"))

    asyncio.run(_run())


def test_manifest_hardening_and_model_seed_resilience_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Cover hardened ModelManifest checks, storage wait retries, Git-root escape, payload filtering, variant checks, SSL_CERT_DIR, empty env vars, and remote orphan pruning."""
    sha = "b" * 64
    base_files = [
        ModelManifestFile(path="config.json", size_bytes=2, sha256=sha),
        ModelManifestFile(path="tokenizer.json", size_bytes=2, sha256=sha),
        ModelManifestFile(path="onnx/model_quantized.onnx", size_bytes=4, sha256=sha),
    ]

    # 1. ModelManifest hardening: blank fields, unsupported variant, >128 files, NFC duplicate, ancestor collision, missing required files, *.tmp/*.pruned.onnx/nested metadata.
    for bad_rel in (
        "onnx/model.tmp",
        "onnx/model_quantized.pruned.onnx",
        "onnx/.manifest.json",
        "onnx/model-manifest.json",
    ):
        with pytest.raises(ModelIntegrityError):
            validate_manifest_rel_path(bad_rel)

    with pytest.raises(ValidationError, match="blank"):
        ModelManifest(model_id="   ", variant="quantized", created_at="2027-01-01T00:00:00Z", files=base_files)
    with pytest.raises(ValidationError, match="blank"):
        ModelManifest(model_id="m", variant="quantized", created_at="   ", files=base_files)
    with pytest.raises(ValidationError, match="Unsupported variant"):
        ModelManifest(model_id="m", variant="int4", created_at="2027-01-01T00:00:00Z", files=base_files)
    with pytest.raises(ValidationError, match="blank"):
        ModelManifest(model_id="m", variant="  ", created_at="2027-01-01T00:00:00Z", files=base_files)

    # >128 files rejected.
    too_many = list(base_files) + [
        ModelManifestFile(path=f"extra/f{i}.bin", size_bytes=1, sha256=sha) for i in range(126)
    ]
    with pytest.raises(ValidationError):
        ModelManifest(model_id="m", variant="quantized", created_at="2027-01-01T00:00:00Z", files=too_many)

    # Unicode NFC casefold duplicate rejected (NFD vs NFC).
    with pytest.raises(ValidationError, match="Duplicate artifact path"):
        ModelManifest(
            model_id="m",
            variant="quantized",
            created_at="2027-01-01T00:00:00Z",
            files=[
                *base_files,
                ModelManifestFile(path="onnx/e\u0301.bin", size_bytes=1, sha256=sha),
                ModelManifestFile(path="onnx/\u00e9.bin", size_bytes=1, sha256=sha),
            ],
        )

    # File-vs-directory ancestor collision rejected (including casefold).
    with pytest.raises(ValidationError, match="ancestor collision"):
        ModelManifest(
            model_id="m",
            variant="quantized",
            created_at="2027-01-01T00:00:00Z",
            files=[*base_files, ModelManifestFile(path="onnx", size_bytes=1, sha256=sha)],
        )
    with pytest.raises(ValidationError, match="ancestor collision"):
        ModelManifest(
            model_id="m",
            variant="quantized",
            created_at="2027-01-01T00:00:00Z",
            files=[*base_files, ModelManifestFile(path="ONNX", size_bytes=1, sha256=sha)],
        )

    # Missing config.json / tokenizer.json / .onnx rejected in ModelManifest.
    with pytest.raises(ValidationError, match=r"config\.json"):
        ModelManifest(
            model_id="m",
            variant="quantized",
            created_at="2027-01-01T00:00:00Z",
            files=[base_files[1], base_files[2]],
        )
    with pytest.raises(ValidationError, match=r"\.onnx"):
        ModelManifest(
            model_id="m",
            variant="quantized",
            created_at="2027-01-01T00:00:00Z",
            files=[base_files[0], base_files[1]],
        )

    async def _run() -> None:
        prefix = "models/hardened"
        src_q = tmp_path / "src-q"
        _populate_harrier_dir(
            src_q,
            variant="quantized",
            extra={
                "onnx/model_quantized.pruned.onnx": b"pruned-ignore",
                "onnx/download.tmp": b"tmp-ignore",
                "onnx/.manifest.json": b'{"ignore": true}',
            },
        )

        # 2. Bounded RustFS readiness retry loop on ensure_bucket() + storage_wait_seconds=0 immediate fail.
        monkeypatch.setattr("svc_embed.services.model_seed._STORAGE_RETRY_INITIAL_DELAY_SECONDS", 0.01)
        monkeypatch.setattr("svc_embed.services.model_seed._STORAGE_RETRY_MAX_DELAY_SECONDS", 0.02)

        class _FlakyBucketStore(FilesystemSnapshotStore):
            def __init__(self, root_dir: Path, *, fail_times: int) -> None:
                super().__init__(root_dir)
                self.fail_times = fail_times
                self.ensure_calls = 0

            async def ensure_bucket(self) -> None:
                self.ensure_calls += 1
                if self.ensure_calls <= self.fail_times:
                    raise StorageError(f"RustFS starting (attempt {self.ensure_calls})")
                await super().ensure_bucket()

        flaky_ok = _FlakyBucketStore(tmp_path / "flaky-ok-store", fail_times=2)
        res_retry = await seed_model_to_store(
            s3_prefix=prefix,
            variant="quantized",
            local_dir=src_q,
            storage_wait_seconds=2.0,
            store=flaky_ok,
        )
        assert res_retry.action == "seeded"
        assert flaky_ok.ensure_calls == 3
        # Ignored files (.pruned.onnx, .tmp, nested .manifest.json) must not be uploaded.
        uploaded_rels = {entry.path for entry in res_retry.manifest.files}
        assert "onnx/model_quantized.pruned.onnx" not in uploaded_rels
        assert "onnx/download.tmp" not in uploaded_rels
        assert "onnx/.manifest.json" not in uploaded_rels

        flaky_zero = _FlakyBucketStore(tmp_path / "flaky-zero-store", fail_times=5)
        with pytest.raises(StorageError, match="RustFS starting"):
            await seed_model_to_store(
                s3_prefix=prefix,
                variant="quantized",
                local_dir=src_q,
                storage_wait_seconds=0.0,
                store=flaky_zero,
            )
        assert flaky_zero.ensure_calls == 1

        with pytest.raises(ValueError, match="storage_wait_seconds"):
            await seed_model_to_store(s3_prefix=prefix, storage_wait_seconds=-1, store=flaky_ok)

        # 3. --force and variant switch prune stale remote objects under <prefix>/ without touching sibling prefix!
        await flaky_ok.put_object_bytes(f"{prefix}-sibling/keep.bin", b"keep-me")
        src_fp16 = tmp_path / "src-fp16"
        _populate_harrier_dir(src_fp16, variant="fp16")
        res_switch = await seed_model_to_store(
            s3_prefix=prefix,
            variant="fp16",
            local_dir=src_fp16,
            force=True,
            store=flaky_ok,
        )
        assert res_switch.action == "seeded"
        remaining_keys = {obj.key for obj in await flaky_ok.list_objects(f"{prefix}/")}
        assert f"{prefix}/onnx/model_quantized.onnx" not in remaining_keys
        assert f"{prefix}/onnx/model_quantized.onnx_data" not in remaining_keys
        assert f"{prefix}/onnx/model_fp16.onnx" in remaining_keys
        assert f"{prefix}/onnx/model_fp16.onnx_data" in remaining_keys
        assert await flaky_ok.head_object(f"{prefix}-sibling/keep.bin") is not None

        # 4. --local-dir guards: 0-byte artifact rejection, cross-variant ONNX rejection, os.walk onerror -> ModelSeedError.
        zero_dir = tmp_path / "zero-byte-src"
        _populate_harrier_dir(zero_dir, variant="quantized")
        (zero_dir / "onnx" / "model_quantized.onnx").write_bytes(b"")
        with pytest.raises(ModelSeedError, match=r"0-byte"):
            await seed_model_to_store(
                s3_prefix=prefix, variant="quantized", local_dir=zero_dir, force=True, store=flaky_ok
            )

        wrong_var_dir = tmp_path / "wrong-var-src"
        _populate_harrier_dir(wrong_var_dir, variant="fp16")
        with pytest.raises(ModelSeedError, match="conflict with requested variant"):
            await seed_model_to_store(
                s3_prefix=prefix, variant="quantized", local_dir=wrong_var_dir, force=True, store=flaky_ok
            )

        mixed_var_dir = tmp_path / "mixed-var-src"
        _populate_harrier_dir(
            mixed_var_dir,
            variant="quantized",
            extra={"onnx/model_fp16.onnx": b"other-variant-graph"},
        )
        with pytest.raises(ModelSeedError, match="conflict with requested variant"):
            await seed_model_to_store(
                s3_prefix=prefix, variant="quantized", local_dir=mixed_var_dir, force=True, store=flaky_ok
            )

        def _fake_walk_error(*_args: Any, **kwargs: Any) -> Any:
            onerror = kwargs.get("onerror")
            assert callable(onerror)
            onerror(PermissionError("unreadable subdir"))
            return iter(())

        with monkeypatch.context() as mp:
            mp.setattr("svc_embed.services.model_seed.os.walk", _fake_walk_error)
            with pytest.raises(ModelSeedError, match="Failed to read model directory"):
                await seed_model_to_store(
                    s3_prefix=prefix, variant="quantized", local_dir=src_q, force=True, store=flaky_ok
                )

        # 5. Staged mode: verifies allowed_rel_paths filtering via direct download_harrier_artifacts.
        def _fake_filter_download(
            target_dir: Path,
            *,
            variant: str = "quantized",
            force: bool = False,
            base_url: str | None = None,
            timeout_seconds: float = 1800.0,
        ) -> tuple[Path, str, str | None, frozenset[str]]:
            del variant, force, base_url, timeout_seconds
            model_dir = Path(target_dir).resolve()
            (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
            (model_dir / "config.json").write_bytes(b'{"ok":true}')
            (model_dir / "tokenizer.json").write_bytes(b'{"v":1}')
            (model_dir / "onnx" / "model_quantized.onnx").write_bytes(b"q-graph")
            (model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"q-weights")
            (model_dir / "onnx" / "model_quantized.pruned.onnx").write_bytes(b"pruned-junk")
            (model_dir / "onnx" / "model_fp16.onnx").write_bytes(b"stale-fp16-in-staging")
            return (
                model_dir,
                "onnx-community/harrier-oss-v1-0.6b-ONNX",
                None,
                frozenset(
                    {
                        "config.json",
                        "tokenizer.json",
                        "onnx/model_quantized.onnx",
                        "onnx/model_quantized.onnx_data",
                    }
                ),
            )

        with monkeypatch.context() as mp:
            mp.setattr("svc_embed.services.model_seed.download_harrier_artifacts", _fake_filter_download)
            res_filtered = await seed_model_to_store(
                s3_prefix=prefix,
                variant="quantized",
                staging_dir=tmp_path / "stage-filter",
                force=True,
                store=flaky_ok,
            )
        assert res_filtered.action == "seeded"
        filtered_rels = {entry.path for entry in res_filtered.manifest.files}
        assert filtered_rels == {
            "config.json",
            "tokenizer.json",
            "onnx/model_quantized.onnx",
            "onnx/model_quantized.onnx_data",
        }

    asyncio.run(_run())

    # 6. CLI main(): empty EIDOS_SEMANTIC_VARIANT="" / LOG_LEVEL="" fall back cleanly to defaults,
    #    and invalid EMBED_SEED_STORAGE_WAIT_SECONDS exits 1.
    empty_env_store = tmp_path / "empty-env-store"
    empty_env_local = tmp_path / "empty-env-local"
    _populate_harrier_dir(empty_env_local, variant="quantized")
    monkeypatch.setenv("STORAGE_BACKEND", "filesystem")
    monkeypatch.setenv("SNAPSHOT_LOCAL_DIR", str(empty_env_store))
    monkeypatch.setenv("EMBED_MODEL_S3_PREFIX", "models/empty-env")
    monkeypatch.setenv("EMBED_SEED_LOCAL_DIR", str(empty_env_local))
    monkeypatch.setenv("EIDOS_SEMANTIC_VARIANT", "")
    monkeypatch.setenv("LOG_LEVEL", "")
    monkeypatch.setenv("EMBED_SEED_STORAGE_WAIT_SECONDS", "0")

    model_seed_main([])
    out_empty = orjson.loads(capsys.readouterr().out)
    assert out_empty["action"] == "seeded"
    assert out_empty["variant"] == "quantized"

    monkeypatch.setenv("EMBED_SEED_STORAGE_WAIT_SECONDS", "not-a-number")
    with pytest.raises(SystemExit) as exc_bad_wait:
        model_seed_main([])
    assert exc_bad_wait.value.code == 1
    monkeypatch.delenv("EMBED_SEED_STORAGE_WAIT_SECONDS", raising=False)

    help_proc = subprocess.run(
        [sys.executable, "-m", "svc_embed.services.model_seed", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0, help_proc.stderr
    assert "--storage-wait-seconds" in help_proc.stdout


def test_offline_fail_closed_storage_env_fp32_data1_and_seed_storage_wait_env(tmp_path: Path) -> None:
    """Verify M22 fail-closed offline storage env, L-EMB-3 fp32 model.onnx_data_1 & required variant files, and L-INF-5 EMBED_SEED_STORAGE_WAIT_SECONDS wiring."""

    async def _run() -> None:
        # 1. M22: Under HF_HUB_OFFLINE=1 with EMBED_MODEL_S3_PREFIX set, missing/invalid storage env & empty model_dir FAIL CLOSED.
        res_no_storage_offline = await sync_model_cache_from_store(
            model_dir=tmp_path / "m-offline-none",
            env={"HF_HUB_OFFLINE": "1", "EMBED_MODEL_S3_PREFIX": "models/harrier"},
        )
        assert res_no_storage_offline.attempted is True
        assert res_no_storage_offline.succeeded is False
        assert res_no_storage_offline.integrity_error is True
        assert res_no_storage_offline.awaiting_seed is False

        res_bad_s3_offline = await sync_model_cache_from_store(
            model_dir=tmp_path / "m-offline-bad",
            env={
                "HF_HUB_OFFLINE": "1",
                "EMBED_MODEL_S3_PREFIX": "models/harrier",
                "STORAGE_BACKEND": "s3",
                "S3_ENDPOINT_URL": "http://rustfs:9000",
            },
        )
        assert res_bad_s3_offline.attempted is True
        assert res_bad_s3_offline.succeeded is False
        assert res_bad_s3_offline.integrity_error is True
        assert res_bad_s3_offline.awaiting_seed is False

        res_empty_dir_offline = await sync_model_cache_from_store(
            model_dir="",
            s3_prefix="models/harrier",
            env={"HF_HUB_OFFLINE": "1"},
        )
        assert res_empty_dir_offline.succeeded is False
        assert res_empty_dir_offline.integrity_error is True

        # App lifespan with HF_HUB_OFFLINE=1 + EMBED_MODEL_S3_PREFIX + missing storage env stays fail-closed (503, gauge -1)!
        worker_argv = _write_fake_embed_worker(tmp_path / "worker.py")
        pool_fail = EmbeddingWorkerPool(
            enabled=True, num_workers=1, model_dir=tmp_path / "m-app-fail", worker_argv=worker_argv
        )
        app_fail = build_svc_embed_app(
            pool=pool_fail,
            internal_token="tok",
            host_env={"HF_HUB_OFFLINE": "1", "EMBED_MODEL_S3_PREFIX": "models/harrier"},
            warm_on_startup=True,
        )
        async with (
            app_fail.router.lifespan_context(app_fail),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app_fail), base_url="http://test") as client,
        ):
            await asyncio.wait_for(app_fail.state.startup_ready_event.wait(), timeout=10.0)
            assert app_fail.state.model_sync_result.integrity_error is True
            assert pool_fail.workers_ready == 0
            assert (await client.get("/readyz")).status_code == 503
            assert "svc_embed_model_sync_status -1\n" in (await client.get("/metrics")).text
            assert (
                await client.post("/v1/embed", headers={"Authorization": "Bearer tok"}, json={"texts": ["x"]})
            ).status_code == 503

        # 2. L-EMB-3: fp32 requires onnx/model.onnx_data_1; stray model.onnx_data_1 rejected in quantized; missing _data rejected.
        store = FilesystemSnapshotStore(tmp_path / "fp32-store")
        prefix = "models/fp32-test"

        fp32_ok = tmp_path / "fp32-ok"
        _populate_harrier_dir(fp32_ok, variant="fp32")
        res_fp32 = await seed_model_to_store(s3_prefix=prefix, variant="fp32", local_dir=fp32_ok, store=store)
        assert res_fp32.action == "seeded"
        assert "onnx/model.onnx_data_1" in {f.path for f in res_fp32.manifest.files}

        fp32_missing_part1 = tmp_path / "fp32-missing-1"
        _populate_harrier_dir(fp32_missing_part1, variant="fp32")
        (fp32_missing_part1 / "onnx" / "model.onnx_data_1").unlink()
        with pytest.raises(ModelSeedError, match=r"model\.onnx_data_1"):
            await seed_model_to_store(
                s3_prefix=prefix, variant="fp32", local_dir=fp32_missing_part1, force=True, store=store
            )

        q_missing_data = tmp_path / "q-missing-data"
        _populate_harrier_dir(q_missing_data, variant="quantized")
        (q_missing_data / "onnx" / "model_quantized.onnx_data").unlink()
        with pytest.raises(ModelSeedError, match=r"missing required 'quantized'"):
            await seed_model_to_store(
                s3_prefix=prefix, variant="quantized", local_dir=q_missing_data, force=True, store=store
            )

        q_with_fp32_data1 = tmp_path / "q-with-fp32-data1"
        _populate_harrier_dir(
            q_with_fp32_data1,
            variant="quantized",
            extra={"onnx/model.onnx_data_1": b"stray-fp32-shard"},
        )
        with pytest.raises(ModelSeedError, match=r"model\.onnx_data_1.*conflict"):
            await seed_model_to_store(
                s3_prefix=prefix, variant="quantized", local_dir=q_with_fp32_data1, force=True, store=store
            )

        # 3. L-INF-5: seed_model_to_store reads and validates EMBED_SEED_STORAGE_WAIT_SECONDS from env when omitted.
        class _FailOnceBucketStore(FilesystemSnapshotStore):
            def __init__(self, root_dir: Path) -> None:
                super().__init__(root_dir)
                self.calls = 0

            async def ensure_bucket(self) -> None:
                self.calls += 1
                raise StorageError("bucket unreachable")

        q_ok = tmp_path / "q-ok"
        _populate_harrier_dir(q_ok, variant="quantized")
        fail_store = _FailOnceBucketStore(tmp_path / "wait-env-store")
        with pytest.raises(StorageError, match="bucket unreachable"):
            await seed_model_to_store(
                s3_prefix="models/wait-env",
                variant="quantized",
                local_dir=q_ok,
                store=fail_store,
                env={"EMBED_SEED_STORAGE_WAIT_SECONDS": "0"},
            )
        assert fail_store.calls == 1

        for bad_wait in ("-1", "nan", "inf", "abc"):
            with pytest.raises(ValueError, match="EMBED_SEED_STORAGE_WAIT_SECONDS"):
                await seed_model_to_store(
                    s3_prefix="models/wait-env",
                    variant="quantized",
                    local_dir=q_ok,
                    store=store,
                    env={"EMBED_SEED_STORAGE_WAIT_SECONDS": bad_wait},
                )

    asyncio.run(_run())
