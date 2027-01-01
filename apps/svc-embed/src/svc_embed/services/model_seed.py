"""Idempotent one-shot Harrier ONNX model seeder uploading verified artifacts + manifest-last to RustFS/S3.

Run directly via ``python -m svc_embed.services.model_seed``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import stat
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import orjson

from factory_core.observability import configure_json_logging
from factory_core.storage import SnapshotStore, StorageError, create_snapshot_store_from_env
from svc_embed.config.settings import DEFAULT_EIDOS_BINARY, DEFAULT_LOG_LEVEL, DEFAULT_SEMANTIC_VARIANT, SERVICE_NAME
from svc_embed.services.model_sync import (
    MODEL_MANIFEST_FILENAME,
    MODEL_MANIFEST_SCHEMA_VERSION,
    ModelIntegrityError,
    ModelManifest,
    ModelManifestFile,
    compute_file_sha256,
    normalize_model_prefix,
    read_model_manifest,
    validate_manifest_rel_path,
)

_logger = logging.getLogger(__name__)

SUPPORTED_VARIANTS: tuple[str, ...] = ("quantized", "fp32", "fp16")
DEFAULT_HARRIER_MODEL_ID = "onnx-community/harrier-oss-v1-0.6b-ONNX"
DEFAULT_SEED_TIMEOUT_SECONDS = 1800.0
_IGNORED_FILENAMES = frozenset({MODEL_MANIFEST_FILENAME, ".manifest.json"})
_TRANSIENT_PREFIXES = (".s3-dl-", ".fs-", ".verify-")
_SETUP_ALLOWLISTED_ENV_KEYS = (
    "PATH",
    "HOME",
    "TMPDIR",
    "LANG",
    "TERM",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
)


class ModelSeedError(RuntimeError):
    """Raised when downloading, validating, or uploading Harrier ONNX artifacts fails."""


@dataclass(frozen=True, slots=True)
class ModelSeedResult:
    """Outcome summary of an idempotent model seeding run."""

    action: Literal["seeded", "skipped"]
    prefix: str
    variant: str
    manifest_key: str
    files_uploaded: int
    manifest: ModelManifest


def _minimal_setup_env(host_env: Mapping[str, str]) -> dict[str, str]:
    """Build a secret-stripped environment for ``eidos index semantic setup`` (no S3/API tokens)."""
    env = {key: host_env[key] for key in _SETUP_ALLOWLISTED_ENV_KEYS if key in host_env}
    env["EIDOS_NO_UPDATE_CHECK"] = "1"
    return env


def _content_type_for_path(rel_path: str) -> str:
    return "application/json" if rel_path.lower().endswith(".json") else "application/octet-stream"


def _should_skip_local_file(rel_path: str) -> bool:
    name = rel_path.rsplit("/", 1)[-1]
    if name in _IGNORED_FILENAMES:
        return True
    return name.startswith(_TRANSIENT_PREFIXES) or name.endswith((".part", ".lock"))


def _collect_local_model_files(model_dir: Path) -> list[tuple[str, Path]]:
    """Collect regular non-transient artifact files under ``model_dir``, rejecting symlinks and escapes."""
    if not model_dir.is_dir():
        raise ModelSeedError(f"Model directory does not exist or is not a directory: '{model_dir}'.")
    root = model_dir.resolve()
    collected: list[tuple[str, Path]] = []

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        for dirname in list(dirnames):
            dir_entry = current / dirname
            if dir_entry.is_symlink():
                raise ModelSeedError(f"Refusing to traverse symlink directory in model path: '{dir_entry}'.")
        for filename in filenames:
            file_path = current / filename
            file_stat = file_path.lstat()
            if stat.S_ISLNK(file_stat.st_mode):
                raise ModelSeedError(f"Refusing to seed symlink file from model directory: '{file_path}'.")
            if not stat.S_ISREG(file_stat.st_mode):
                raise ModelSeedError(f"Refusing to seed non-regular file from model directory: '{file_path}'.")
            rel_posix = file_path.relative_to(root).as_posix()
            if _should_skip_local_file(rel_posix):
                continue
            try:
                norm_rel = validate_manifest_rel_path(rel_posix)
            except (StorageError, ModelIntegrityError) as exc:
                raise ModelSeedError(f"Invalid artifact path '{rel_posix}': {exc}") from exc
            resolved = file_path.resolve()
            if not resolved.is_relative_to(root):
                raise ModelSeedError(f"Model artifact escapes model directory: '{rel_posix}'.")
            collected.append((norm_rel, resolved))

    if not collected:
        raise ModelSeedError(f"Model directory contains no seedable artifacts: '{model_dir}'.")

    collected.sort(key=lambda item: item[0])
    rel_names = {rel for rel, _ in collected}
    if "config.json" not in rel_names or "tokenizer.json" not in rel_names:
        raise ModelSeedError(
            f"Model directory '{model_dir}' is missing required metadata files ('config.json', 'tokenizer.json')."
        )
    if not any(rel.endswith(".onnx") for rel in rel_names):
        raise ModelSeedError(f"Model directory '{model_dir}' contains no '.onnx' model graph file.")
    return collected


def _build_manifest_for_files(
    files: Sequence[tuple[str, Path]],
    *,
    model_id: str,
    revision: str | None,
    variant: str,
) -> ModelManifest:
    """Hash all collected model files sequentially (streaming 64 KiB reads) and return a validated ModelManifest."""
    entries: list[ModelManifestFile] = []
    for rel_path, file_path in files:
        size_bytes = file_path.stat().st_size
        digest = compute_file_sha256(file_path)
        entries.append(ModelManifestFile(path=rel_path, size_bytes=size_bytes, sha256=digest))
    return ModelManifest(
        schema_version=MODEL_MANIFEST_SCHEMA_VERSION,
        model_id=model_id.strip() or DEFAULT_HARRIER_MODEL_ID,
        revision=revision.strip() if isinstance(revision, str) and revision.strip() else None,
        variant=variant,
        created_at=datetime.now(UTC).isoformat(),
        files=entries,
    )


def _run_eidos_semantic_setup(
    *,
    eidos_binary: str,
    variant: str,
    force: bool,
    eidos_dir: Path,
    host_env: Mapping[str, str],
    timeout_seconds: float,
) -> tuple[Path, str, str | None]:
    """Invoke ``eidos index semantic setup`` (eidos-ai==1.4.0 CLI) into an isolated staging directory."""
    eidos_dir.mkdir(parents=True, exist_ok=True)
    argv = [eidos_binary, "index", "semantic", "setup", "--model", variant]
    if force:
        argv.append("--force")
    argv.extend(["--path", str(eidos_dir.resolve()), "--json"])

    try:
        proc = subprocess.run(
            argv,
            env=_minimal_setup_env(host_env),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except OSError as exc:
        raise ModelSeedError(f"Failed to invoke '{eidos_binary}' for model setup: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ModelSeedError(f"'{eidos_binary} index semantic setup' timed out after {timeout_seconds}s.") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:400]
        raise ModelSeedError(f"'{eidos_binary} index semantic setup' failed (exit {proc.returncode}): {detail}")

    try:
        payload = orjson.loads(proc.stdout.encode("utf-8"))
    except orjson.JSONDecodeError as exc:
        raise ModelSeedError(f"'{eidos_binary} index semantic setup' returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ModelSeedError(f"'{eidos_binary} index semantic setup' returned non-object JSON payload.")

    raw_model_dir = payload.get("model_dir")
    if isinstance(raw_model_dir, str) and raw_model_dir.strip():
        resolved_model_dir = Path(raw_model_dir.strip()).resolve()
    else:
        resolved_model_dir = (eidos_dir / ".cache" / "models" / "harrier-oss-v1-0.6b").resolve()
    if not resolved_model_dir.is_dir():
        raise ModelSeedError(f"Model setup completed but model_dir does not exist: '{resolved_model_dir}'.")

    raw_model_id = payload.get("model_id")
    model_id = (
        raw_model_id.strip() if isinstance(raw_model_id, str) and raw_model_id.strip() else DEFAULT_HARRIER_MODEL_ID
    )
    raw_revision = payload.get("revision")
    revision = raw_revision.strip() if isinstance(raw_revision, str) and raw_revision.strip() else None
    return resolved_model_dir, model_id, revision


async def _check_existing_seed(
    *,
    store: SnapshotStore,
    norm_prefix: str,
    variant: str,
    expected_model_id: str | None,
    expected_revision: str | None,
) -> ModelManifest | None:
    """Return existing manifest if valid, matching target variant/metadata, and all objects exist with expected sizes."""
    try:
        bundle = await read_model_manifest(store, norm_prefix)
    except ModelIntegrityError as exc:
        _logger.warning("Existing model manifest under '%s' is invalid (%s); re-seeding.", norm_prefix, exc)
        return None
    if bundle is None:
        return None

    manifest, _ = bundle
    if manifest.variant.strip().lower() != variant:
        _logger.info(
            "Existing manifest variant '%s' under '%s' differs from requested '%s'; re-seeding.",
            manifest.variant,
            norm_prefix,
            variant,
        )
        return None
    if expected_model_id is not None and manifest.model_id != expected_model_id:
        _logger.info(
            "Existing manifest model_id '%s' under '%s' differs from requested '%s'; re-seeding.",
            manifest.model_id,
            norm_prefix,
            expected_model_id,
        )
        return None
    if expected_revision is not None and manifest.revision != expected_revision:
        _logger.info(
            "Existing manifest revision '%s' under '%s' differs from requested '%s'; re-seeding.",
            manifest.revision,
            norm_prefix,
            expected_revision,
        )
        return None

    remote_objects = await store.list_objects(f"{norm_prefix}/")
    remote_map = {obj.key: obj for obj in remote_objects}
    for entry in manifest.files:
        key = f"{norm_prefix}/{entry.path}"
        meta = remote_map.get(key)
        if meta is None or meta.size_bytes != entry.size_bytes:
            _logger.warning(
                "Existing model seed under '%s' is incomplete or size-mismatched on '%s'; re-seeding.",
                norm_prefix,
                key,
            )
            return None
    return manifest


async def seed_model_to_store(
    *,
    s3_prefix: str,
    variant: str = DEFAULT_SEMANTIC_VARIANT,
    local_dir: str | Path | None = None,
    staging_dir: str | Path | None = None,
    eidos_binary: str = DEFAULT_EIDOS_BINARY,
    model_id: str | None = None,
    revision: str | None = None,
    force: bool = False,
    skip_ensure_bucket: bool = False,
    timeout_seconds: float = DEFAULT_SEED_TIMEOUT_SECONDS,
    store: SnapshotStore | None = None,
    env: Mapping[str, str] | None = None,
) -> ModelSeedResult:
    """Idempotently seed pinned Harrier ONNX artifacts into ``store`` with payload-first, manifest-last ordering."""
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a finite positive number.")
    norm_variant = variant.strip().lower()
    if norm_variant not in SUPPORTED_VARIANTS:
        raise ValueError(f"Unsupported variant '{variant}'; expected one of {', '.join(SUPPORTED_VARIANTS)}.")
    try:
        norm_prefix = normalize_model_prefix(s3_prefix)
    except StorageError as exc:
        raise ModelSeedError(f"Invalid S3 model prefix '{s3_prefix}': {exc}") from exc

    explicit_model_id = model_id.strip() if isinstance(model_id, str) and model_id.strip() else None
    explicit_revision = revision.strip() if isinstance(revision, str) and revision.strip() else None
    source = os.environ if env is None else env
    manifest_key = f"{norm_prefix}/{MODEL_MANIFEST_FILENAME}"

    owned_store: SnapshotStore | None = None
    active_store = store
    if active_store is None:
        try:
            owned_store = create_snapshot_store_from_env(source)
            active_store = owned_store
        except (StorageError, OSError, ValueError) as exc:
            raise ModelSeedError(f"Failed to initialize SnapshotStore for model seeding: {exc}") from exc

    try:
        if not skip_ensure_bucket:
            await active_store.ensure_bucket()

        if not force:
            existing = await _check_existing_seed(
                store=active_store,
                norm_prefix=norm_prefix,
                variant=norm_variant,
                expected_model_id=explicit_model_id,
                expected_revision=explicit_revision,
            )
            if existing is not None:
                _logger.info(
                    "Model prefix '%s' already seeded with verified manifest (%d files, variant=%s); skipping.",
                    norm_prefix,
                    len(existing.files),
                    existing.variant,
                )
                return ModelSeedResult(
                    action="skipped",
                    prefix=norm_prefix,
                    variant=norm_variant,
                    manifest_key=manifest_key,
                    files_uploaded=0,
                    manifest=existing,
                )

        async def _upload_from_dir(
            source_model_dir: Path,
            resolved_model_id: str,
            resolved_revision: str | None,
        ) -> ModelSeedResult:
            files = await asyncio.to_thread(_collect_local_model_files, source_model_dir)
            manifest = await asyncio.to_thread(
                _build_manifest_for_files,
                files,
                model_id=explicit_model_id or resolved_model_id,
                revision=explicit_revision if explicit_revision is not None else resolved_revision,
                variant=norm_variant,
            )
            file_lookup = dict(files)
            # Atomic publication order: upload every payload object FIRST; publish model-manifest.json LAST.
            for entry in manifest.files:
                remote_key = f"{norm_prefix}/{entry.path}"
                await active_store.put_object_file(
                    remote_key,
                    file_lookup[entry.path],
                    content_type=_content_type_for_path(entry.path),
                    content_sha256=entry.sha256,
                )
                _logger.info("Uploaded model artifact '%s' (%d bytes).", remote_key, entry.size_bytes)

            manifest_bytes = orjson.dumps(manifest.model_dump(mode="json"))
            await active_store.put_object_bytes(
                manifest_key,
                manifest_bytes,
                content_type="application/json",
            )
            _logger.info(
                "Published model manifest '%s' (%d files, variant=%s).",
                manifest_key,
                len(manifest.files),
                manifest.variant,
            )
            return ModelSeedResult(
                action="seeded",
                prefix=norm_prefix,
                variant=norm_variant,
                manifest_key=manifest_key,
                files_uploaded=len(manifest.files),
                manifest=manifest,
            )

        if local_dir is not None:
            return await _upload_from_dir(
                Path(local_dir).resolve(),
                explicit_model_id or DEFAULT_HARRIER_MODEL_ID,
                explicit_revision,
            )

        if staging_dir is not None:
            staging_root = Path(staging_dir).resolve()
            staging_root.mkdir(parents=True, exist_ok=True)
            model_dir, detected_id, detected_rev = await asyncio.to_thread(
                _run_eidos_semantic_setup,
                eidos_binary=eidos_binary,
                variant=norm_variant,
                force=force,
                eidos_dir=staging_root / "eidos",
                host_env=source,
                timeout_seconds=timeout_seconds,
            )
            return await _upload_from_dir(model_dir, detected_id, detected_rev)

        with tempfile.TemporaryDirectory(prefix="eidos-model-seed-") as tmp_dir:
            model_dir, detected_id, detected_rev = await asyncio.to_thread(
                _run_eidos_semantic_setup,
                eidos_binary=eidos_binary,
                variant=norm_variant,
                force=force,
                eidos_dir=Path(tmp_dir) / "eidos",
                host_env=source,
                timeout_seconds=timeout_seconds,
            )
            return await _upload_from_dir(model_dir, detected_id, detected_rev)
    finally:
        if owned_store is not None:
            await owned_store.aclose()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m svc_embed.services.model_seed",
        description="Idempotently seed pinned Harrier ONNX artifacts and SHA-256 manifest into RustFS/S3.",
    )
    parser.add_argument(
        "--s3-prefix",
        default=None,
        help="Target S3/RustFS prefix (defaults to EMBED_MODEL_S3_PREFIX).",
    )
    parser.add_argument(
        "--variant",
        choices=SUPPORTED_VARIANTS,
        default=None,
        help="Harrier ONNX model variant (defaults to EIDOS_SEMANTIC_VARIANT or 'quantized').",
    )
    parser.add_argument(
        "--local-dir",
        type=Path,
        default=None,
        help="Import artifacts from a pre-staged local directory instead of downloading via eidos CLI.",
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        default=None,
        help="Working directory for 'eidos index semantic setup' downloads (defaults to EMBED_SEED_STAGING_DIR or temp dir).",
    )
    parser.add_argument(
        "--eidos-binary",
        default=None,
        help="Path to isolated /opt/eidos binary (defaults to EIDOS_BINARY or 'eidos').",
    )
    parser.add_argument("--model-id", default=None, help="Optional model_id override recorded in model-manifest.json.")
    parser.add_argument("--revision", default=None, help="Optional revision override recorded in model-manifest.json.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download/re-import and overwrite existing objects and manifest in storage.",
    )
    parser.add_argument(
        "--skip-ensure-bucket",
        action="store_true",
        help="Skip calling ensure_bucket() before checking/uploading objects.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=DEFAULT_SEED_TIMEOUT_SECONDS,
        help="Timeout in seconds for 'eidos index semantic setup' (default: 1800).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint for ``python -m svc_embed.services.model_seed``."""
    args = _parse_args(argv)
    configure_json_logging(SERVICE_NAME, level=os.environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL), stream=sys.stderr)

    s3_prefix = args.s3_prefix if args.s3_prefix is not None else os.environ.get("EMBED_MODEL_S3_PREFIX", "")
    variant = (
        args.variant if args.variant is not None else os.environ.get("EIDOS_SEMANTIC_VARIANT", DEFAULT_SEMANTIC_VARIANT)
    )
    eidos_binary = (
        args.eidos_binary if args.eidos_binary is not None else os.environ.get("EIDOS_BINARY", DEFAULT_EIDOS_BINARY)
    )
    raw_local_dir = (
        args.local_dir
        if args.local_dir is not None
        else (Path(val) if (val := os.environ.get("EMBED_SEED_LOCAL_DIR", "").strip()) else None)
    )
    raw_staging_dir = (
        args.staging_dir
        if args.staging_dir is not None
        else (Path(val) if (val := os.environ.get("EMBED_SEED_STAGING_DIR", "").strip()) else None)
    )

    if not s3_prefix.strip():
        _logger.error("EMBED_MODEL_S3_PREFIX or --s3-prefix is required.")
        raise SystemExit(1)

    try:
        result = asyncio.run(
            seed_model_to_store(
                s3_prefix=s3_prefix,
                variant=variant,
                local_dir=raw_local_dir,
                staging_dir=raw_staging_dir,
                eidos_binary=eidos_binary,
                model_id=args.model_id,
                revision=args.revision,
                force=bool(args.force),
                skip_ensure_bucket=bool(args.skip_ensure_bucket),
                timeout_seconds=args.timeout_seconds,
            )
        )
    except (ModelSeedError, StorageError, ValueError) as exc:
        _logger.error("Model seeding failed: %s", exc)
        raise SystemExit(1) from exc

    summary = {
        "action": result.action,
        "prefix": result.prefix,
        "variant": result.variant,
        "manifest_key": result.manifest_key,
        "files_uploaded": result.files_uploaded,
        "files_total": len(result.manifest.files),
        "model_id": result.manifest.model_id,
        "revision": result.manifest.revision,
    }
    sys.stdout.write(orjson.dumps(summary).decode("utf-8") + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()


__all__ = [
    "DEFAULT_HARRIER_MODEL_ID",
    "DEFAULT_SEED_TIMEOUT_SECONDS",
    "SUPPORTED_VARIANTS",
    "ModelSeedError",
    "ModelSeedResult",
    "main",
    "seed_model_to_store",
]
