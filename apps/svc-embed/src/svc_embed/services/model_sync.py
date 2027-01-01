"""RustFS/S3 startup model-cache sync with SHA-256 manifest integrity verification for Harrier ONNX artifacts."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import orjson
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from factory_core.storage import (
    ObjectNotFoundError,
    SnapshotStore,
    StorageError,
    create_snapshot_store_from_env,
    validate_object_key,
    validate_prefix,
)

_logger = logging.getLogger(__name__)

MODEL_MANIFEST_FILENAME = "model-manifest.json"
MODEL_MANIFEST_SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 1024 * 1024  # 1 MiB safety cap on model-manifest.json
_HASH_CHUNK_SIZE = 65_536
_SHA256_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_TRANSIENT_PREFIXES = (".s3-dl-", ".fs-", ".verify-")
_IGNORED_MANIFEST_NAMES = frozenset({MODEL_MANIFEST_FILENAME, ".manifest.json"})


class ModelIntegrityError(RuntimeError):
    """Raised when a model manifest or downloaded artifact fails integrity or path-safety verification."""


def validate_manifest_rel_path(rel_path: str) -> str:
    """Validate a manifest-relative POSIX artifact path, blocking traversal, drives, symlinks, and temp names."""
    norm = validate_object_key(rel_path)
    if ":" in norm:
        raise ModelIntegrityError(f"Model manifest path must not contain ':': {rel_path!r}")
    if norm in _IGNORED_MANIFEST_NAMES:
        raise ModelIntegrityError(f"Model manifest must not reference metadata file: {rel_path!r}")
    for seg in norm.split("/"):
        if seg.startswith(_TRANSIENT_PREFIXES) or seg.endswith((".part", ".lock")):
            raise ModelIntegrityError(f"Model manifest path references transient file segment: {rel_path!r}")
    return norm


class ModelManifestFile(BaseModel):
    """Single verified model artifact entry inside ``model-manifest.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)
    sha256: str

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        try:
            return validate_manifest_rel_path(value)
        except StorageError as exc:
            raise ValueError(str(exc)) from exc
        except ModelIntegrityError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("sha256 must be a 64-character hex string.")
        norm = value.strip().lower()
        if not _SHA256_HEX_RE.fullmatch(norm):
            raise ValueError(f"sha256 must be a 64-character lowercase hex digest, got {value!r}.")
        return norm


class ModelManifest(BaseModel):
    """Versioned SHA-256 integrity manifest written last by ``svc_embed.services.model_seed``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = MODEL_MANIFEST_SCHEMA_VERSION
    model_id: str = Field(min_length=1)
    revision: str | None = None
    variant: str = Field(min_length=1)
    created_at: str = Field(min_length=1)
    files: list[ModelManifestFile] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_unique_paths(self) -> ModelManifest:
        seen: set[str] = set()
        for entry in self.files:
            key = entry.path.lower()
            if key in seen:
                raise ValueError(f"Duplicate artifact path in model manifest: {entry.path!r}")
            seen.add(key)
        return self


@dataclass(frozen=True, slots=True)
class ModelSyncResult:
    """Outcome summary of a startup model-cache sync and manifest verification attempt."""

    attempted: bool
    succeeded: bool
    files_downloaded: int = 0
    prefix: str | None = None
    target_dir: str | None = None
    warning: str | None = None
    manifest_verified: bool = False
    integrity_error: bool = False


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of a local file using bounded 64 KiB reads."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_model_prefix(prefix: str) -> str:
    """Validate and normalize an S3 model prefix with trailing slashes stripped."""
    cleaned = validate_prefix(prefix.strip()).rstrip("/")
    if not cleaned:
        raise StorageError("Model S3 prefix must not be empty or '/'.")
    return cleaned


def _safe_target_path(target_root: Path, rel_path: str) -> Path:
    """Resolve ``rel_path`` beneath ``target_root``, rejecting symlink components and directory escapes."""
    norm = validate_manifest_rel_path(rel_path)
    candidate = target_root
    for segment in norm.split("/"):
        candidate = candidate / segment
        if candidate.is_symlink():
            raise ModelIntegrityError(f"Refusing to access symlink in model directory: {norm!r}")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(target_root) or resolved == target_root:
        raise ModelIntegrityError(f"Model artifact path escapes target directory: {norm!r}")
    return resolved


def _write_bytes_atomically(dest: Path, data: bytes) -> None:
    """Atomically write bytes to ``dest`` via sibling temp file and ``os.replace``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".verify-")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _has_storage_env_configured(source: Mapping[str, str]) -> bool:
    return bool(
        source.get("STORAGE_BACKEND", "").strip()
        or source.get("S3_ENDPOINT_URL", "").strip()
        or source.get("SNAPSHOT_LOCAL_DIR", "").strip()
    )


async def read_model_manifest(store: SnapshotStore, prefix: str) -> tuple[ModelManifest, bytes] | None:
    """Read and strictly validate ``<prefix>/model-manifest.json`` from ``store``.

    Returns ``None`` when the manifest object does not exist. Raises ``ModelIntegrityError`` on oversized,
    malformed, or schema-invalid manifests, and propagates ``StorageError`` for transient storage failures.
    """
    norm_prefix = normalize_model_prefix(prefix)
    manifest_key = f"{norm_prefix}/{MODEL_MANIFEST_FILENAME}"
    head = await store.head_object(manifest_key)
    if head is None:
        return None
    if head.size_bytes > MAX_MANIFEST_BYTES:
        raise ModelIntegrityError(
            f"Model manifest '{manifest_key}' exceeds maximum size ({head.size_bytes} > {MAX_MANIFEST_BYTES} bytes)."
        )

    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in store.get_object_stream(manifest_key):
            total += len(chunk)
            if total > MAX_MANIFEST_BYTES:
                raise ModelIntegrityError(
                    f"Model manifest '{manifest_key}' exceeded maximum size of {MAX_MANIFEST_BYTES} bytes."
                )
            chunks.append(chunk)
    except ObjectNotFoundError as exc:
        raise ModelIntegrityError(f"Model manifest '{manifest_key}' disappeared during download.") from exc

    raw_bytes = b"".join(chunks)
    try:
        parsed = orjson.loads(raw_bytes)
    except orjson.JSONDecodeError as exc:
        raise ModelIntegrityError(f"Model manifest '{manifest_key}' is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ModelIntegrityError(f"Model manifest '{manifest_key}' must be a JSON object.")
    try:
        manifest = ModelManifest.model_validate(parsed)
    except ValidationError as exc:
        raise ModelIntegrityError(f"Model manifest '{manifest_key}' failed validation: {exc}") from exc
    return manifest, raw_bytes


async def _verify_and_sync_manifest(
    *,
    store: SnapshotStore,
    norm_prefix: str,
    target_root: Path,
    manifest: ModelManifest,
    manifest_bytes: bytes,
) -> int:
    """Verify remote presence/sizes and sync every manifest artifact atomically with SHA-256 verification."""
    remote_objects = await store.list_objects(f"{norm_prefix}/")
    remote_map = {obj.key: obj for obj in remote_objects}

    for entry in manifest.files:
        remote_key = f"{norm_prefix}/{entry.path}"
        meta = remote_map.get(remote_key)
        if meta is None:
            raise ModelIntegrityError(f"Model artifact missing from storage: '{remote_key}'.")
        if meta.size_bytes != entry.size_bytes:
            raise ModelIntegrityError(
                f"Remote size mismatch for '{remote_key}': manifest expects {entry.size_bytes} bytes, "
                f"storage has {meta.size_bytes} bytes."
            )

    downloaded = 0
    for entry in manifest.files:
        remote_key = f"{norm_prefix}/{entry.path}"
        dest = _safe_target_path(target_root, entry.path)
        if dest.exists() and not dest.is_file():
            raise ModelIntegrityError(f"Target model artifact path is not a regular file: {entry.path!r}")
        if dest.is_file() and dest.stat().st_size == entry.size_bytes:
            local_sha = await asyncio.to_thread(compute_file_sha256, dest)
            if hmac.compare_digest(local_sha, entry.sha256):
                continue

        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp_dest = dest.parent / f".verify-{secrets.token_hex(6)}.part"
        try:
            try:
                await store.get_object_to_file(remote_key, tmp_dest)
            except (ObjectNotFoundError, StorageError, OSError) as exc:
                if dest.exists() and not dest.is_symlink():
                    dest.unlink(missing_ok=True)
                raise ModelIntegrityError(f"Failed to download model artifact '{remote_key}': {exc}") from exc

            actual_size = tmp_dest.stat().st_size
            if actual_size != entry.size_bytes:
                if dest.exists() and not dest.is_symlink():
                    dest.unlink(missing_ok=True)
                raise ModelIntegrityError(
                    f"Downloaded size mismatch for '{entry.path}': expected {entry.size_bytes} bytes, "
                    f"received {actual_size} bytes."
                )
            actual_sha = await asyncio.to_thread(compute_file_sha256, tmp_dest)
            if not hmac.compare_digest(actual_sha, entry.sha256):
                if dest.exists() and not dest.is_symlink():
                    dest.unlink(missing_ok=True)
                raise ModelIntegrityError(
                    f"SHA-256 mismatch for '{entry.path}': expected {entry.sha256}, got {actual_sha}."
                )
            os.replace(tmp_dest, dest)
            downloaded += 1
        finally:
            tmp_dest.unlink(missing_ok=True)

    local_manifest_path = target_root / MODEL_MANIFEST_FILENAME
    if local_manifest_path.is_symlink():
        raise ModelIntegrityError(f"Refusing to overwrite symlink manifest path: '{local_manifest_path}'.")
    await asyncio.to_thread(_write_bytes_atomically, local_manifest_path, manifest_bytes)
    return downloaded


async def sync_model_cache_from_store(
    *,
    model_dir: str | Path | None = None,
    s3_prefix: str | None = None,
    store: SnapshotStore | None = None,
    env: Mapping[str, str] | None = None,
    require_manifest: bool | None = None,
) -> ModelSyncResult:
    """Download Harrier ONNX artifacts from RustFS/S3 to ``EIDOS_SEMANTIC_MODEL_DIR`` with manifest verification.

    - When ``EMBED_MODEL_S3_PREFIX`` (or ``s3_prefix``) is unset/empty, returns immediately without touching storage.
    - Whenever ``model-manifest.json`` exists in storage, strictly verifies path safety, remote presence, sizes,
      and SHA-256 checksums using temp-file download + atomic ``os.replace``. Any failure returns
      ``succeeded=False, manifest_verified=False, integrity_error=True`` so ``svc-embed`` refuses to serve broken weights.
    - In air-gapped mode (``HF_HUB_OFFLINE=1`` or ``require_manifest=True``), a missing manifest also fails closed
      with ``integrity_error=True``.
    - Transient storage outages before manifest validation remain fail-open so pre-mounted ``/models`` volumes continue
      working when object storage is temporarily unreachable.
    """
    source = os.environ if env is None else env
    resolved_prefix = s3_prefix.strip() if s3_prefix is not None else source.get("EMBED_MODEL_S3_PREFIX", "").strip()
    resolved_dir_raw = (
        str(model_dir).strip() if model_dir is not None else source.get("EIDOS_SEMANTIC_MODEL_DIR", "/models").strip()
    )
    if not resolved_prefix:
        return ModelSyncResult(
            attempted=False,
            succeeded=True,
            files_downloaded=0,
            prefix=None,
            target_dir=resolved_dir_raw or None,
        )
    if not resolved_dir_raw:
        warning = "EMBED_MODEL_S3_PREFIX is set but EIDOS_SEMANTIC_MODEL_DIR is empty; skipping model cache sync."
        _logger.warning(warning)
        return ModelSyncResult(
            attempted=False,
            succeeded=False,
            files_downloaded=0,
            prefix=resolved_prefix,
            target_dir=None,
            warning=warning,
        )

    effective_require_manifest = (
        require_manifest if require_manifest is not None else source.get("HF_HUB_OFFLINE", "").strip() == "1"
    )
    target_dir = Path(resolved_dir_raw)

    try:
        norm_prefix = normalize_model_prefix(resolved_prefix)
    except StorageError as exc:
        warning = f"Invalid EMBED_MODEL_S3_PREFIX '{resolved_prefix}': {exc}"
        _logger.error(warning)
        return ModelSyncResult(
            attempted=True,
            succeeded=False,
            files_downloaded=0,
            prefix=resolved_prefix,
            target_dir=str(target_dir),
            warning=warning,
            manifest_verified=False,
            integrity_error=True,
        )

    owned_store: SnapshotStore | None = None
    active_store = store
    if active_store is None:
        if not _has_storage_env_configured(source):
            warning = (
                "EMBED_MODEL_S3_PREFIX is set without S3/storage environment variables; "
                "falling back to local model directory."
            )
            _logger.warning(warning)
            return ModelSyncResult(
                attempted=False,
                succeeded=False,
                files_downloaded=0,
                prefix=resolved_prefix,
                target_dir=str(target_dir),
                warning=warning,
            )
        try:
            owned_store = create_snapshot_store_from_env(source)
            active_store = owned_store
        except (StorageError, OSError, ValueError) as exc:
            warning = f"Failed to initialize SnapshotStore for model sync: {exc}"
            _logger.warning(warning)
            return ModelSyncResult(
                attempted=True,
                succeeded=False,
                files_downloaded=0,
                prefix=resolved_prefix,
                target_dir=str(target_dir),
                warning=warning,
            )

    manifest_present = False
    try:
        target_root = target_dir.resolve()
        target_root.mkdir(parents=True, exist_ok=True)
        manifest_bundle = await read_model_manifest(active_store, norm_prefix)
        if manifest_bundle is None:
            if effective_require_manifest:
                warning = (
                    f"Missing '{MODEL_MANIFEST_FILENAME}' under storage prefix '{norm_prefix}' "
                    "(required when HF_HUB_OFFLINE=1). Run 'python -m svc_embed.services.model_seed' first."
                )
                _logger.error(warning)
                return ModelSyncResult(
                    attempted=True,
                    succeeded=False,
                    files_downloaded=0,
                    prefix=resolved_prefix,
                    target_dir=str(target_dir),
                    warning=warning,
                    manifest_verified=False,
                    integrity_error=True,
                )
            warning = (
                f"Model manifest '{MODEL_MANIFEST_FILENAME}' not found under '{norm_prefix}'; "
                "syncing without SHA-256 verification because HF_HUB_OFFLINE is not '1'."
            )
            _logger.warning(warning)
            downloaded = await active_store.sync_prefix_to_dir(resolved_prefix, target_root)
            return ModelSyncResult(
                attempted=True,
                succeeded=True,
                files_downloaded=downloaded,
                prefix=resolved_prefix,
                target_dir=str(target_dir),
                warning=warning,
                manifest_verified=False,
                integrity_error=False,
            )

        manifest_present = True
        manifest, manifest_bytes = manifest_bundle
        downloaded = await _verify_and_sync_manifest(
            store=active_store,
            norm_prefix=norm_prefix,
            target_root=target_root,
            manifest=manifest,
            manifest_bytes=manifest_bytes,
        )
        _logger.info(
            "Verified and synced %d Harrier model artifact(s) (%d total) from storage prefix '%s' into '%s'.",
            downloaded,
            len(manifest.files),
            norm_prefix,
            target_root,
        )
        return ModelSyncResult(
            attempted=True,
            succeeded=True,
            files_downloaded=downloaded,
            prefix=resolved_prefix,
            target_dir=str(target_dir),
            manifest_verified=True,
            integrity_error=False,
        )
    except ModelIntegrityError as exc:
        warning = f"Model integrity verification failed for prefix '{norm_prefix}': {exc}"
        _logger.error(warning)
        return ModelSyncResult(
            attempted=True,
            succeeded=False,
            files_downloaded=0,
            prefix=resolved_prefix,
            target_dir=str(target_dir),
            warning=warning,
            manifest_verified=False,
            integrity_error=True,
        )
    except Exception as exc:
        if manifest_present:
            warning = f"Model integrity verification failed for prefix '{norm_prefix}': {exc}"
            _logger.error(warning)
            return ModelSyncResult(
                attempted=True,
                succeeded=False,
                files_downloaded=0,
                prefix=resolved_prefix,
                target_dir=str(target_dir),
                warning=warning,
                manifest_verified=False,
                integrity_error=True,
            )
        warning = f"Model cache sync from prefix '{resolved_prefix}' failed (falling back to local models): {exc}"
        _logger.warning(warning)
        return ModelSyncResult(
            attempted=True,
            succeeded=False,
            files_downloaded=0,
            prefix=resolved_prefix,
            target_dir=str(target_dir),
            warning=warning,
            manifest_verified=False,
            integrity_error=False,
        )
    finally:
        if owned_store is not None:
            await owned_store.aclose()


__all__ = [
    "MAX_MANIFEST_BYTES",
    "MODEL_MANIFEST_FILENAME",
    "MODEL_MANIFEST_SCHEMA_VERSION",
    "ModelIntegrityError",
    "ModelManifest",
    "ModelManifestFile",
    "ModelSyncResult",
    "compute_file_sha256",
    "normalize_model_prefix",
    "read_model_manifest",
    "sync_model_cache_from_store",
    "validate_manifest_rel_path",
]
