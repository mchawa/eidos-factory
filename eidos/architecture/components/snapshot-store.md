---
type: tech/component
id: CMP-SNAPSHOT-STORE
title: "S3/RustFS SigV4 & Filesystem Snapshot Store"
container: CNT-FACTORY-STORAGE
status: active
source_path:
  - "packages/factory-core/src/factory_core/storage/base.py"
  - "packages/factory-core/src/factory_core/storage/sigv4.py"
  - "packages/factory-core/src/factory_core/storage/s3.py"
  - "packages/factory-core/src/factory_core/storage/filesystem.py"
domain: DOM-REMOTE-INDEXING
---
# Component: S3/RustFS SigV4 & Filesystem Snapshot Store

## Responsibility
Implements the `SnapshotStore` protocol across `S3SnapshotStore` (async `httpx` + pure-stdlib AWS SigV4 path-style signing for RustFS `:9000`, AWS S3, GCS, and R2) and `FilesystemSnapshotStore` (local/test fallback with atomic writes). Supports streaming PUT with pre-computed `x-amz-content-sha256`, streaming GET, HEAD, DELETE, expat-safe paginated `list_objects` returning `StoredObjectMeta` (with `last_modified` for grace-aged orphan GC), presigned GET URL generation honoring `S3_PUBLIC_ENDPOINT_URL` (canonicalizing `Host` without default `:80`/`:443`), `ensure_bucket`, startup `sync_prefix_to_dir` for optional model caches, key traversal rejection (`validate_object_key`), immutable content-addressed `snapshot_object_key`, and static Eidos Portal bundle helpers (`portal_object_prefix`, `portal_object_key`, `PORTAL_CONTENT_TYPES`, multi-pass percent-decoded `validate_portal_asset_path`, `is_immutable_portal_asset`).

## Public Surface
- `SnapshotStore`
- `S3SnapshotStore`
- `S3Config`
- `FilesystemSnapshotStore`
- `StoredObjectMeta`
- `StorageError`
- `ObjectNotFoundError`
- `SigV4Credentials`
- `PORTAL_CONTENT_TYPES`
- `sign_s3_request`
- `presign_s3_get_url`
- `snapshot_object_key`
- `portal_object_prefix`
- `portal_object_key`
- `is_immutable_portal_asset`
- `validate_object_key`
- `validate_portal_asset_path`
- `validate_prefix`
