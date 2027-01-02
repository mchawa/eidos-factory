"""Object storage abstraction (S3/RustFS SigV4 and local filesystem) for snapshots and model caches."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from factory_core.storage.base import (
    PORTAL_CONTENT_TYPES,
    ObjectNotFoundError,
    SnapshotStore,
    StorageError,
    StoredObjectMeta,
    is_immutable_portal_asset,
    portal_object_key,
    portal_object_prefix,
    repo_object_segment,
    snapshot_object_key,
    validate_object_key,
    validate_portal_asset_path,
    validate_portal_prefix,
    validate_prefix,
)
from factory_core.storage.filesystem import FilesystemSnapshotStore
from factory_core.storage.s3 import (
    DEFAULT_S3_MAX_LIST_OBJECTS,
    DEFAULT_S3_MAX_LIST_PAGES,
    DEFAULT_S3_MAX_RETRIES,
    DEFAULT_S3_MULTIPART_PART_SIZE_BYTES,
    DEFAULT_S3_MULTIPART_THRESHOLD_BYTES,
    DEFAULT_S3_TIMEOUT_SECONDS,
    S3Config,
    S3SnapshotStore,
)
from factory_core.storage.sigv4 import (
    EMPTY_PAYLOAD_SHA256,
    UNSIGNED_PAYLOAD,
    SigV4Credentials,
    presign_s3_get_url,
    sign_s3_request,
)


def create_snapshot_store_from_env(env: Mapping[str, str] | None = None) -> SnapshotStore:
    """Build a SnapshotStore from canonical STORAGE_BACKEND / S3_* / SNAPSHOT_LOCAL_DIR environment variables."""
    source = os.environ if env is None else env
    backend = source.get("STORAGE_BACKEND", "").strip().lower()
    if not backend:
        backend = "s3" if source.get("S3_ENDPOINT_URL", "").strip() else "filesystem"

    if backend == "filesystem":
        local_dir = source.get("SNAPSHOT_LOCAL_DIR", "").strip() or ".eidos-factory-snapshots"
        return FilesystemSnapshotStore(Path(local_dir))

    if backend == "s3":
        return S3SnapshotStore(S3Config.from_env(source))

    raise StorageError(f"Unsupported STORAGE_BACKEND '{backend}'; expected 's3' or 'filesystem'.")


__all__ = [
    "DEFAULT_S3_MAX_LIST_OBJECTS",
    "DEFAULT_S3_MAX_LIST_PAGES",
    "DEFAULT_S3_MAX_RETRIES",
    "DEFAULT_S3_MULTIPART_PART_SIZE_BYTES",
    "DEFAULT_S3_MULTIPART_THRESHOLD_BYTES",
    "DEFAULT_S3_TIMEOUT_SECONDS",
    "EMPTY_PAYLOAD_SHA256",
    "PORTAL_CONTENT_TYPES",
    "UNSIGNED_PAYLOAD",
    "FilesystemSnapshotStore",
    "ObjectNotFoundError",
    "S3Config",
    "S3SnapshotStore",
    "SigV4Credentials",
    "SnapshotStore",
    "StorageError",
    "StoredObjectMeta",
    "create_snapshot_store_from_env",
    "is_immutable_portal_asset",
    "portal_object_key",
    "portal_object_prefix",
    "presign_s3_get_url",
    "repo_object_segment",
    "sign_s3_request",
    "snapshot_object_key",
    "validate_object_key",
    "validate_portal_asset_path",
    "validate_portal_prefix",
    "validate_prefix",
]
