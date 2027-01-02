"""RustFS/S3 startup model-cache sync with SHA-256 manifest integrity verification for Harrier ONNX artifacts."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import os
import re
import secrets
import tempfile
import unicodedata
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
MAX_MANIFEST_FILES = 128
SUPPORTED_VARIANTS: tuple[str, ...] = ("quantized", "fp32", "fp16")
_HASH_CHUNK_SIZE = 65_536
_SHA256_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_TRANSIENT_PREFIXES = (".s3-dl-", ".fs-", ".verify-")
_TRANSIENT_SUFFIXES = (".part", ".lock", ".tmp", ".pruned.onnx")
_IGNORED_MANIFEST_NAMES = frozenset({MODEL_MANIFEST_FILENAME, ".manifest.json"})


class ModelIntegrityError(RuntimeError):
    """Raised when a model manifest or downloaded artifact fails integrity or path-safety verification."""


def is_ignored_model_rel_path(rel_path: str) -> bool:
    """Return True when a relative POSIX path targets metadata, transient, temp, or pruned sidecar files."""
    segments = rel_path.split("/")
    if segments[-1] in _IGNORED_MANIFEST_NAMES:
        return True
    return any(seg.startswith(_TRANSIENT_PREFIXES) or seg.endswith(_TRANSIENT_SUFFIXES) for seg in segments)


def validate_manifest_rel_path(rel_path: str) -> str:
    """Validate a manifest-relative POSIX artifact path, blocking traversal, drives, symlinks, and temp names."""
    norm = validate_object_key(rel_path)
    if ":" in norm:
        raise ModelIntegrityError(f"Model manifest path must not contain ':': {rel_path!r}")
    segments = norm.split("/")
    if segments[-1] in _IGNORED_MANIFEST_NAMES:
        raise ModelIntegrityError(f"Model manifest must not reference metadata file: {rel_path!r}")
    for seg in segments:
        if seg.startswith(_TRANSIENT_PREFIXES) or seg.endswith(_TRANSIENT_SUFFIXES):
            raise ModelIntegrityError(f"Model manifest path references transient or pruned file segment: {rel_path!r}")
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
    files: list[ModelManifestFile] = Field(min_length=1, max_length=MAX_MANIFEST_FILES)

    @field_validator("model_id", "created_at")
    @classmethod
    def _validate_non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned

    @field_validator("revision")
    @classmethod
    def _validate_revision(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("variant")
    @classmethod
    def _validate_variant(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("variant must not be blank.")
        if cleaned not in SUPPORTED_VARIANTS:
            raise ValueError(f"Unsupported variant {value!r}; expected one of {', '.join(SUPPORTED_VARIANTS)}.")
        return cleaned

    @model_validator(mode="after")
    def _validate_files(self) -> ModelManifest:
        seen_folded: set[str] = set()
        for entry in self.files:
            folded = unicodedata.normalize("NFC", entry.path).casefold()
            if folded in seen_folded:
                raise ValueError(f"Duplicate artifact path in model manifest: {entry.path!r}")
            seen_folded.add(folded)

        for entry in self.files:
            folded_parts = unicodedata.normalize("NFC", entry.path).casefold().split("/")
            for depth in range(1, len(folded_parts)):
                ancestor = "/".join(folded_parts[:depth])
                if ancestor in seen_folded:
                    raise ValueError(
                        f"File-vs-directory ancestor collision in model manifest: {entry.path!r} collides with {ancestor!r}"
                    )

        rel_paths = {entry.path for entry in self.files}
        if "config.json" not in rel_paths or "tokenizer.json" not in rel_paths:
            raise ValueError("Model manifest must include required metadata files ('config.json', 'tokenizer.json').")
        if not any(path.endswith(".onnx") for path in rel_paths):
            raise ValueError("Model manifest must include at least one '.onnx' model graph file.")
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
    awaiting_seed: bool = False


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


def _ensure_parent_dirs(parent: Path, root: Path, created_dirs: list[Path]) -> None:
    """Create missing directories between ``root`` and ``parent``, recording newly created paths for rollback."""
    missing: list[Path] = []
    cur = parent
    while cur != root and not cur.exists():
        missing.append(cur)
        cur = cur.parent
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)
        created_dirs.append(directory)


def _prune_stale_local_files(target_root: Path, keep_rel_paths: set[str]) -> int:
    """Remove non-manifest files (stale sidecars, old variants, pruned ONNX graphs) and empty dirs in ``target_root``."""
    pruned = 0
    for dirpath, dirnames, filenames in os.walk(target_root, topdown=False, followlinks=False):
        current = Path(dirpath)
        for filename in filenames:
            file_path = current / filename
            rel_posix = file_path.relative_to(target_root).as_posix()
            if rel_posix not in keep_rel_paths:
                file_path.unlink(missing_ok=True)
                pruned += 1
        for dirname in dirnames:
            dir_path = current / dirname
            if dir_path.is_symlink():
                dir_path.unlink(missing_ok=True)
                pruned += 1
            else:
                with contextlib.suppress(OSError):
                    dir_path.rmdir()
    return pruned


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
    """Verify remote presence/sizes and stage ALL manifest downloads before atomically committing them."""
    remote_objects = await store.list_objects(f"{norm_prefix}/")
    remote_map = {obj.key: obj for obj in remote_objects}

    local_manifest_path = target_root / MODEL_MANIFEST_FILENAME
    if local_manifest_path.is_symlink():
        raise ModelIntegrityError(f"Refusing to overwrite symlink manifest path: '{local_manifest_path}'.")
    if local_manifest_path.exists() and not local_manifest_path.is_file():
        raise ModelIntegrityError(f"Target model manifest path is not a regular file: '{local_manifest_path}'.")

    resolved_entries: list[tuple[ModelManifestFile, Path]] = []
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
        dest = _safe_target_path(target_root, entry.path)
        if dest.exists() and not dest.is_file():
            raise ModelIntegrityError(f"Target model artifact path is not a regular file: {entry.path!r}")
        resolved_entries.append((entry, dest))

    staged_moves: list[tuple[Path, Path]] = []
    staged_temps: list[Path] = []
    created_dirs: list[Path] = []
    committed = False
    try:
        # Phase 1: Download and verify EVERY missing/outdated artifact into temp files without mutating target files.
        for entry, dest in resolved_entries:
            if dest.is_file() and dest.stat().st_size == entry.size_bytes:
                local_sha = await asyncio.to_thread(compute_file_sha256, dest)
                if hmac.compare_digest(local_sha, entry.sha256):
                    continue

            remote_key = f"{norm_prefix}/{entry.path}"
            _ensure_parent_dirs(dest.parent, target_root, created_dirs)
            tmp_dest = dest.parent / f".verify-{secrets.token_hex(8)}.part"
            staged_temps.append(tmp_dest)
            try:
                await store.get_object_to_file(remote_key, tmp_dest)
            except ObjectNotFoundError as exc:
                raise ModelIntegrityError(f"Failed to download model artifact '{remote_key}': {exc}") from exc

            actual_size = tmp_dest.stat().st_size
            if actual_size != entry.size_bytes:
                raise ModelIntegrityError(
                    f"Downloaded size mismatch for '{entry.path}': expected {entry.size_bytes} bytes, "
                    f"received {actual_size} bytes."
                )
            actual_sha = await asyncio.to_thread(compute_file_sha256, tmp_dest)
            if not hmac.compare_digest(actual_sha, entry.sha256):
                raise ModelIntegrityError(
                    f"SHA-256 mismatch for '{entry.path}': expected {entry.sha256}, got {actual_sha}."
                )
            staged_moves.append((tmp_dest, dest))

        # Phase 2: All downloads passed size + SHA-256 verification; atomically replace target files and manifest.
        for tmp_dest, dest in staged_moves:
            os.replace(tmp_dest, dest)
        committed = True
        await asyncio.to_thread(_write_bytes_atomically, local_manifest_path, manifest_bytes)
    finally:
        for tmp_path in staged_temps:
            tmp_path.unlink(missing_ok=True)
        if not committed:
            for directory in reversed(created_dirs):
                with contextlib.suppress(OSError):
                    directory.rmdir()

    keep_rel_paths = {entry.path for entry in manifest.files} | {MODEL_MANIFEST_FILENAME}
    pruned = await asyncio.to_thread(_prune_stale_local_files, target_root, keep_rel_paths)
    if pruned > 0:
        _logger.info("Pruned %d stale non-manifest file(s) from '%s'.", pruned, target_root)
    return len(staged_moves)


async def sync_model_cache_from_store(
    *,
    model_dir: str | Path | None = None,
    s3_prefix: str | None = None,
    store: SnapshotStore | None = None,
    env: Mapping[str, str] | None = None,
    require_manifest: bool | None = None,
    expected_variant: str | None = None,
) -> ModelSyncResult:
    """Download Harrier ONNX artifacts from RustFS/S3 to ``EIDOS_SEMANTIC_MODEL_DIR`` with manifest verification.

    - When ``EMBED_MODEL_S3_PREFIX`` (or ``s3_prefix``) is unset/empty, returns immediately without touching storage.
    - Whenever ``model-manifest.json`` exists in storage, strictly verifies variant parity (when configured),
      path safety, remote presence, sizes, and SHA-256 checksums across ALL files before committing via atomic
      ``os.replace`` and pruning stale local files. Any failure returns ``succeeded=False, manifest_verified=False,
      integrity_error=True`` so ``svc-embed`` refuses to serve broken weights without tearing existing caches.
    - In air-gapped mode (``HF_HUB_OFFLINE=1`` or ``require_manifest=True``), missing or invalid storage
      configuration (or an empty ``EIDOS_SEMANTIC_MODEL_DIR``) fails closed with ``integrity_error=True`` instead
      of silently skipping sync, while a missing manifest or pre-manifest transient storage/filesystem outage
      returns ``awaiting_seed=True, integrity_error=False`` so ``svc-embed`` keeps ``/readyz`` and ``/v1/embed``
      fail-closed (``503``) while retrying until ``model-seed`` completes.
    - When ``HF_HUB_OFFLINE`` is not ``1`` and ``require_manifest`` is not ``True``, pre-manifest storage outages
      remain fail-open so pre-mounted ``/models`` volumes continue working.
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
    effective_require_manifest = (
        require_manifest if require_manifest is not None else source.get("HF_HUB_OFFLINE", "").strip() == "1"
    )
    if not resolved_dir_raw:
        if effective_require_manifest:
            warning = (
                "EMBED_MODEL_S3_PREFIX is set under HF_HUB_OFFLINE=1 but EIDOS_SEMANTIC_MODEL_DIR is empty; "
                "failing closed."
            )
            _logger.error(warning)
            return ModelSyncResult(
                attempted=False,
                succeeded=False,
                files_downloaded=0,
                prefix=resolved_prefix,
                target_dir=None,
                warning=warning,
                manifest_verified=False,
                integrity_error=True,
                awaiting_seed=False,
            )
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

    raw_expected_variant = (
        expected_variant if expected_variant is not None else source.get("EIDOS_SEMANTIC_VARIANT", "")
    )
    resolved_expected_variant = (
        raw_expected_variant.strip().lower()
        if isinstance(raw_expected_variant, str) and raw_expected_variant.strip()
        else None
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
            awaiting_seed=False,
        )

    owned_store: SnapshotStore | None = None
    active_store = store
    if active_store is None:
        if not _has_storage_env_configured(source):
            if effective_require_manifest:
                warning = (
                    "EMBED_MODEL_S3_PREFIX is set under HF_HUB_OFFLINE=1 without S3/storage environment variables; "
                    "failing closed instead of falling back to local model directory."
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
                    awaiting_seed=False,
                )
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
            if effective_require_manifest:
                warning = (
                    f"Failed to initialize SnapshotStore for model sync under HF_HUB_OFFLINE=1 (failing closed): {exc}"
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
                    awaiting_seed=False,
                )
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
                    "(awaiting 'python -m svc_embed.services.model_seed' under HF_HUB_OFFLINE=1)."
                )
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
                    awaiting_seed=True,
                )
            warning = (
                f"Model manifest '{MODEL_MANIFEST_FILENAME}' not found under '{norm_prefix}'; "
                "syncing without SHA-256 verification because HF_HUB_OFFLINE is not '1'."
            )
            _logger.warning(warning)
            downloaded = await active_store.sync_prefix_to_dir(f"{norm_prefix}/", target_root)
            return ModelSyncResult(
                attempted=True,
                succeeded=True,
                files_downloaded=downloaded,
                prefix=resolved_prefix,
                target_dir=str(target_dir),
                warning=warning,
                manifest_verified=False,
                integrity_error=False,
                awaiting_seed=False,
            )

        manifest_present = True
        manifest, manifest_bytes = manifest_bundle
        if resolved_expected_variant is not None and manifest.variant != resolved_expected_variant:
            raise ModelIntegrityError(
                f"Model manifest variant '{manifest.variant}' under '{norm_prefix}' does not match "
                f"expected EIDOS_SEMANTIC_VARIANT '{resolved_expected_variant}'."
            )

        downloaded = await _verify_and_sync_manifest(
            store=active_store,
            norm_prefix=norm_prefix,
            target_root=target_root,
            manifest=manifest,
            manifest_bytes=manifest_bytes,
        )
        _logger.info(
            "Verified and synced %d Harrier model artifact(s) (%d total, variant=%s) from storage prefix '%s' into '%s'.",
            downloaded,
            len(manifest.files),
            manifest.variant,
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
            awaiting_seed=False,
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
            awaiting_seed=False,
        )
    except Exception as exc:
        if manifest_present:
            warning = f"Transient model sync error after reading manifest for prefix '{norm_prefix}' (retrying): {exc}"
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
                awaiting_seed=True,
            )
        if effective_require_manifest:
            warning = (
                f"Transient storage/filesystem error while checking '{MODEL_MANIFEST_FILENAME}' under prefix "
                f"'{norm_prefix}' (awaiting storage/seed readiness): {exc}"
            )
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
                awaiting_seed=True,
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
            awaiting_seed=False,
        )
    finally:
        if owned_store is not None:
            await owned_store.aclose()


__all__ = [
    "MAX_MANIFEST_BYTES",
    "MAX_MANIFEST_FILES",
    "MODEL_MANIFEST_FILENAME",
    "MODEL_MANIFEST_SCHEMA_VERSION",
    "SUPPORTED_VARIANTS",
    "ModelIntegrityError",
    "ModelManifest",
    "ModelManifestFile",
    "ModelSyncResult",
    "compute_file_sha256",
    "is_ignored_model_rel_path",
    "normalize_model_prefix",
    "read_model_manifest",
    "sync_model_cache_from_store",
    "validate_manifest_rel_path",
]
