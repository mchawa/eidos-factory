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
    snapshot_object_key,
    validate_object_key,
    validate_portal_asset_path,
    validate_prefix,
)
from factory_core.storage.filesystem import FilesystemSnapshotStore
from factory_core.storage.s3 import S3Config, S3SnapshotStore
from factory_core.storage.sigv4 import (
    EMPTY_PAYLOAD_SHA256,
    UNSIGNED_PAYLOAD,
    SigV4Credentials,
    presign_s3_get_url,
    sign_s3_request,
)


def _parse_bool(raw: str | None, *, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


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
        endpoint_url = source.get("S3_ENDPOINT_URL", "").strip()
        bucket = source.get("S3_BUCKET", "").strip()
        access_key_id = source.get("S3_ACCESS_KEY_ID", "").strip()
        secret_access_key = source.get("S3_SECRET_ACCESS_KEY", "").strip()
        region = source.get("S3_REGION", "").strip() or "us-east-1"
        force_path_style = _parse_bool(source.get("S3_FORCE_PATH_STYLE"), default=True)
        public_endpoint_url = source.get("S3_PUBLIC_ENDPOINT_URL", "").strip() or None
        session_token = source.get("S3_SESSION_TOKEN", "").strip() or None
        missing = [
            name
            for name, val in (
                ("S3_ENDPOINT_URL", endpoint_url),
                ("S3_BUCKET", bucket),
                ("S3_ACCESS_KEY_ID", access_key_id),
                ("S3_SECRET_ACCESS_KEY", secret_access_key),
            )
            if not val
        ]
        if missing:
            raise StorageError(f"Missing required S3 storage environment variables: {', '.join(missing)}")
        return S3SnapshotStore(
            S3Config(
                endpoint_url=endpoint_url,
                bucket=bucket,
                access_key_id=access_key_id,
                secret_access_key=secret_access_key,
                region=region,
                force_path_style=force_path_style,
                public_endpoint_url=public_endpoint_url,
                session_token=session_token,
            )
        )

    raise StorageError(f"Unsupported STORAGE_BACKEND '{backend}'; expected 's3' or 'filesystem'.")


__all__ = [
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
    "sign_s3_request",
    "snapshot_object_key",
    "validate_object_key",
    "validate_portal_asset_path",
    "validate_prefix",
]
