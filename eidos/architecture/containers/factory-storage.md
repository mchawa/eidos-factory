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
  - id: DEC-STORAGE-IMMUTABLE-PORTAL-PREFIXES
    title: "Address Portal Bundles Under Immutable Content-Addressed Prefixes While Accepting Legacy Prefixes"
    decision: "Extend portal_object_prefix and portal_object_key with an optional build_id parameter emitting portals/repo-{id}/{commit_sha}-{build_id} (canonical lowercase) while providing validate_portal_prefix to accept both legacy portals/repo-{id}/{commit_sha} and immutable portals/repo-{id}/{commit_sha}-{build_id} prefixes across worker-indexer and api-index."
    rationale: "Prevents concurrent or forced rebuilds of the same commit SHA from mutating live portal assets in place under active signed capability tickets, while preserving rolling-upgrade compatibility with existing snapshots."
    rejected_alternatives:
      - option: "Keep overwriting portals/repo-{id}/{commit_sha}/ in place on rebuild"
        reason_rejected: "Races in-flight portal HTML/asset reads and violates immutable content-addressed storage assumptions."
      - option: "Break backward compatibility with existing portals/repo-{id}/{commit_sha} database rows"
        reason_rejected: "Would invalidate already-built portals during rolling upgrades until every repository rebuilds."
    graduated_from: DLT-2027-006-HARDEN-SECURITY-DAD1
---
# Container: S3/RustFS & Filesystem Snapshot Storage Library

## Architectural Boundary
Persistence-tier object-storage library implementing `SnapshotStore` for immutable content-addressed `.zst`/`.gz` Eidos SQLite snapshots (`snapshots/repo-{repo_id}/{commit_sha}/{schema_version}_{emb_ver}/{uncompressed_sha256[:16]}/index.db.{zst|gz}`), static Eidos Portal bundles (`portals/repo-{repo_id}/{commit_sha}[-{build_id}]/...`), and optional Harrier ONNX model-cache synchronization (`sync_prefix_to_dir` with trailing-`/` prefix isolation). Supports region-aware `ensure_bucket` (`LocationConstraint` outside `us-east-1`, `S3_AUTO_CREATE_BUCKET=false`, `SKIP_BUCKET_ENSURE=true`), configurable timeouts/retries/multipart uploads, non-blocking file I/O, bounded `list_objects`, `S3_SESSION_TOKEN`, RFC 3986 SigV4 canonicalization, and IPv6 literal path-style URLs. Consumed by `CNT-API-INDEX`, `CNT-WORKER-INDEXER`, and optionally `CNT-SVC-EMBED` (zero PostgreSQL dependency).

## Public Surface
- `DEFAULT_S3_MAX_LIST_OBJECTS`
- `DEFAULT_S3_MAX_LIST_PAGES`
- `DEFAULT_S3_MAX_RETRIES`
- `DEFAULT_S3_MULTIPART_PART_SIZE_BYTES`
- `DEFAULT_S3_MULTIPART_THRESHOLD_BYTES`
- `DEFAULT_S3_TIMEOUT_SECONDS`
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
- `validate_portal_prefix`
- `validate_prefix`
