---
type: tech/container
id: CNT-FACTORY-STORAGE
title: "S3/RustFS & Filesystem Snapshot Storage Library"
status: active
container_type: library
runtime: "Python 3.14 / httpx / stdlib AWS SigV4"
source_path: "packages/factory-core/src/factory_core/storage"
domain: DOM-REMOTE-INDEXING
tier: persistence

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-STORAGE-HTTPX-SIGV4-PATH-STYLE
    title: "Implement S3/RustFS Storage Using Async httpx and Stdlib AWS SigV4 Without boto3"
    decision: "Implement SnapshotStore behind S3SnapshotStore using async httpx and pure-stdlib AWS SigV4 path-style signing (supporting RustFS :9000, AWS S3, GCS, and R2), streaming PUT with pre-computed x-amz-content-sha256, streaming GET, paginated expat-safe list_objects returning StoredObjectMeta, presigned GET URLs honoring S3_PUBLIC_ENDPOINT_URL, and startup sync_prefix_to_dir for optional model caches, paired with FilesystemSnapshotStore for local/test usage."
    rationale: "Keeps the dependency tree lean and fully async while supporting Apache-2.0 RustFS path-style addressing and end-to-end streaming integrity."
    rejected_alternatives:
      - option: "Depend on boto3 or aiobotocore"
        reason_rejected: "Adds heavy transitive packages and blocking I/O wrappers for a small S3 object-store surface."
---
# Container: S3/RustFS & Filesystem Snapshot Storage Library

## Architectural Boundary
Persistence-tier object-storage library implementing `SnapshotStore` for immutable content-addressed `.zst`/`.gz` Eidos SQLite snapshots (`snapshots/repo-{repo_id}/{commit_sha}/{schema_version}_{emb_ver}/{uncompressed_sha256[:16]}/index.db.{zst|gz}`), static Eidos Portal bundles (`portals/repo-{repo_id}/{commit_sha}/...`), and optional Harrier ONNX model-cache synchronization (`sync_prefix_to_dir`). Consumed by `CNT-API-INDEX`, `CNT-WORKER-INDEXER`, and optionally `CNT-SVC-EMBED` (zero PostgreSQL dependency).

## Public Surface
- `EMPTY_PAYLOAD_SHA256`
- `PORTAL_CONTENT_TYPES`
- `UNSIGNED_PAYLOAD`
- `FilesystemSnapshotStore`
- `ObjectNotFoundError`
- `S3Config`
- `S3SnapshotStore`
- `SigV4Credentials`
- `SnapshotStore`
- `StorageError`
- `StoredObjectMeta`
- `create_snapshot_store_from_env`
- `is_immutable_portal_asset`
- `portal_object_key`
- `portal_object_prefix`
- `presign_s3_get_url`
- `sign_s3_request`
- `snapshot_object_key`
- `validate_object_key`
- `validate_portal_asset_path`
- `validate_prefix`
