"""Optional RustFS/S3 startup model-cache sync for Harrier ONNX artifacts."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from factory_core.storage import SnapshotStore, StorageError, create_snapshot_store_from_env

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ModelSyncResult:
    """Outcome summary of an optional startup model-cache sync attempt."""

    attempted: bool
    succeeded: bool
    files_downloaded: int = 0
    prefix: str | None = None
    target_dir: str | None = None
    warning: str | None = None


def _has_storage_env_configured(source: Mapping[str, str]) -> bool:
    return bool(
        source.get("STORAGE_BACKEND", "").strip()
        or source.get("S3_ENDPOINT_URL", "").strip()
        or source.get("SNAPSHOT_LOCAL_DIR", "").strip()
    )


async def sync_model_cache_from_store(
    *,
    model_dir: str | Path | None = None,
    s3_prefix: str | None = None,
    store: SnapshotStore | None = None,
    env: Mapping[str, str] | None = None,
) -> ModelSyncResult:
    """Download Harrier ONNX artifacts from RustFS/S3 to EIDOS_SEMANTIC_MODEL_DIR on startup (fail-open).

    When ``EMBED_MODEL_S3_PREFIX`` (or ``s3_prefix``) is unset/empty, returns immediately without touching
    object storage. On storage misconfiguration or transient errors, logs a warning and returns a
    fail-open ``ModelSyncResult`` so pre-mounted local ``/models`` volumes continue working.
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

    target_dir = Path(resolved_dir_raw)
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

    try:
        downloaded = await active_store.sync_prefix_to_dir(resolved_prefix, target_dir)
        _logger.info(
            "Synced %d Harrier model artifact(s) from storage prefix '%s' into '%s'.",
            downloaded,
            resolved_prefix,
            target_dir,
        )
        return ModelSyncResult(
            attempted=True,
            succeeded=True,
            files_downloaded=downloaded,
            prefix=resolved_prefix,
            target_dir=str(target_dir),
        )
    except Exception as exc:
        warning = f"Model cache sync from prefix '{resolved_prefix}' failed (falling back to local models): {exc}"
        _logger.warning(warning)
        return ModelSyncResult(
            attempted=True,
            succeeded=False,
            files_downloaded=0,
            prefix=resolved_prefix,
            target_dir=str(target_dir),
            warning=warning,
        )
    finally:
        if owned_store is not None:
            await owned_store.aclose()


__all__ = ["ModelSyncResult", "sync_model_cache_from_store"]
