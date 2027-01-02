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
Implements the `SnapshotStore` protocol across `S3SnapshotStore` (async `httpx` + pure-stdlib AWS SigV4 path-style signing for RustFS `:9000`, AWS S3, GCS, and R2, with `S3Config.from_env()` wiring `S3_SESSION_TOKEN`, `S3_TIMEOUT_SECONDS`, `S3_MAX_RETRIES`, `S3_MULTIPART_THRESHOLD_BYTES`, `S3_MULTIPART_PART_SIZE_BYTES`, `S3_MAX_LIST_PAGES`, `S3_MAX_LIST_OBJECTS`, `S3_AUTO_CREATE_BUCKET`, and `SKIP_BUCKET_ENSURE`; RFC 3986 query parsing preserving `+` as `%2B`, merged mixed-case header canonicalization, and forced path-style URLs for IPv6/IP literal hosts) and `FilesystemSnapshotStore` (local/test fallback with atomic writes). Supports streaming PUT with pre-computed `x-amz-content-sha256` and automatic S3 multipart upload (with abort on failure) for large payloads, `asyncio.to_thread` non-blocking file I/O, exponential-backoff retries on transient 429/5xx/transport errors, streaming GET, HEAD, DELETE, bounded expat-safe paginated `list_objects` returning `StoredObjectMeta` (with `last_modified` for grace-aged orphan GC and repeated-continuation-token guards), presigned GET URL generation honoring `S3_PUBLIC_ENDPOINT_URL` (canonicalizing `Host` without default `:80`/`:443`), region-aware `ensure_bucket` (sending `LocationConstraint` when `region != "us-east-1"`, handling `BucketAlreadyOwnedByYou`/`BucketAlreadyExists` idempotently, and returning cleanly on `HEAD 403` when `S3_AUTO_CREATE_BUCKET=false` or skipping when `SKIP_BUCKET_ENSURE=true`), trailing-`/` isolated startup `sync_prefix_to_dir` for optional model caches, key traversal rejection (`validate_object_key`), single-segment self-describing `repo_object_segment` (`{slug_part}--{repo_id}` with legacy `repo-{repo_id}` fallback), immutable content-addressed `snapshot_object_key`, and static Eidos Portal bundle helpers (`portal_object_prefix`, `portal_object_key` with optional `build_id` and `repo_slug`, `validate_portal_prefix`, `PORTAL_CONTENT_TYPES`, multi-pass percent-decoded `validate_portal_asset_path`, `is_immutable_portal_asset`).

## Public Surface
- `DEFAULT_S3_MAX_LIST_OBJECTS`
- `DEFAULT_S3_MAX_LIST_PAGES`
- `DEFAULT_S3_MAX_RETRIES`
- `DEFAULT_S3_MULTIPART_PART_SIZE_BYTES`
- `DEFAULT_S3_MULTIPART_THRESHOLD_BYTES`
- `DEFAULT_S3_TIMEOUT_SECONDS`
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
- `repo_object_segment`
- `snapshot_object_key`
- `portal_object_prefix`
- `portal_object_key`
- `is_immutable_portal_asset`
- `validate_object_key`
- `validate_portal_asset_path`
- `validate_portal_prefix`
- `validate_prefix`
