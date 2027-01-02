"""SnapshotStore protocol, object key validation, content-addressed key builder, and storage exceptions."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import unquote

_HEX_SHA_RE = re.compile(r"\A[0-9a-fA-F]{7,64}\Z")
_HEX_DIGEST_RE = re.compile(r"\A[0-9a-fA-F]{16,64}\Z")
_SAFE_VERSION_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
_SAFE_PORTAL_BUILD_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,63}\Z")
_SAFE_PORTAL_SEGMENT_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,199}\Z")
_IMMUTABLE_PORTAL_ASSET_RE = re.compile(
    r"\Aassets/[A-Za-z0-9._-]+-[0-9a-f]{8,64}\.(?:js|mjs|css|woff2?|png|jpe?g|webp|gif|svg|ico)\Z"
)

PORTAL_CONTENT_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".txt": "text/plain; charset=utf-8",
}


class StorageError(RuntimeError):
    """Raised when an object storage operation fails."""


class ObjectNotFoundError(StorageError):
    """Raised when a requested object key does not exist in object storage."""


@dataclass(frozen=True, slots=True)
class StoredObjectMeta:
    """Metadata describing a stored object in S3/RustFS or local filesystem storage."""

    key: str
    size_bytes: int
    last_modified: datetime | None = None
    etag: str | None = None
    content_type: str | None = None


def validate_object_key(key: str) -> str:
    """Validate and normalize an S3/filesystem object key, rejecting path traversal and control characters."""
    if not isinstance(key, str) or not key or key != key.strip():
        raise StorageError("Object key must be a non-empty string without leading or trailing whitespace.")
    if "\\" in key or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
        raise StorageError(f"Object key contains forbidden control characters or backslashes: {key!r}")
    if key.startswith("/") or key.endswith("/"):
        raise StorageError(f"Object key must not start or end with '/': {key!r}")
    segments = key.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise StorageError(f"Object key contains empty or traversal segments: {key!r}")
    return key


def validate_prefix(prefix: str) -> str:
    """Validate an optional object listing prefix (may be empty or end with '/')."""
    if not isinstance(prefix, str):
        raise StorageError("Object prefix must be a string.")
    if not prefix:
        return ""
    if prefix != prefix.strip():
        raise StorageError("Object prefix must not have leading or trailing whitespace.")
    if "\\" in prefix or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in prefix):
        raise StorageError(f"Object prefix contains forbidden characters: {prefix!r}")
    if prefix.startswith("/"):
        raise StorageError(f"Object prefix must not start with '/': {prefix!r}")
    trimmed = prefix.rstrip("/")
    if trimmed:
        validate_object_key(trimmed)
    return prefix


def snapshot_object_key(
    *,
    repo_id: int,
    commit_sha: str,
    schema_version: str,
    embedding_schema_version: str | None,
    uncompressed_sha256: str,
    encoding: Literal["zstd", "gzip"],
) -> str:
    """Build an immutable content-addressed S3 key for a compressed Eidos snapshot.

    Format: ``snapshots/repo-{repo_id}/{commit_sha}/{schema_version}_{emb_ver_or_none}/{uncompressed_sha256[:16]}/index.db.{zst|gz}``
    """
    if isinstance(repo_id, bool) or repo_id < 1:
        raise StorageError("repo_id must be a positive integer.")
    clean_sha = commit_sha.strip().lower()
    if not _HEX_SHA_RE.fullmatch(clean_sha):
        raise StorageError(f"Invalid commit_sha for snapshot key: {commit_sha!r}")
    clean_schema = schema_version.strip()
    if not _SAFE_VERSION_RE.fullmatch(clean_schema) or clean_schema in (".", ".."):
        raise StorageError(f"Invalid schema_version for snapshot key: {schema_version!r}")
    raw_emb = (embedding_schema_version or "").strip()
    if not raw_emb:
        clean_emb = "none"
    else:
        if not _SAFE_VERSION_RE.fullmatch(raw_emb) or raw_emb in (".", ".."):
            raise StorageError(f"Invalid embedding_schema_version for snapshot key: {embedding_schema_version!r}")
        clean_emb = raw_emb
    clean_digest = uncompressed_sha256.strip().lower()
    if not _HEX_DIGEST_RE.fullmatch(clean_digest):
        raise StorageError(f"Invalid uncompressed_sha256 for snapshot key: {uncompressed_sha256!r}")
    if encoding == "zstd":
        ext = "zst"
    elif encoding == "gzip":
        ext = "gz"
    else:
        raise StorageError(f"Unsupported snapshot encoding: {encoding!r}")
    key = f"snapshots/repo-{repo_id}/{clean_sha}/{clean_schema}_{clean_emb}/{clean_digest[:16]}/index.db.{ext}"
    return validate_object_key(key)


def portal_object_prefix(*, repo_id: int, commit_sha: str, build_id: str | None = None) -> str:
    """Build a content-addressed S3 prefix for a repository's static Eidos Portal bundle (no trailing '/').

    Format:
    - ``portals/repo-{repo_id}/{commit_sha}`` when ``build_id`` is omitted (backwards-compatible)
    - ``portals/repo-{repo_id}/{commit_sha}-{build_id}`` when ``build_id`` is provided (immutable per build)
    """
    if isinstance(repo_id, bool) or repo_id < 1:
        raise StorageError("repo_id must be a positive integer.")
    clean_sha = commit_sha.strip().lower()
    if not _HEX_SHA_RE.fullmatch(clean_sha):
        raise StorageError(f"Invalid commit_sha for portal prefix: {commit_sha!r}")
    if build_id is None:
        return validate_prefix(f"portals/repo-{repo_id}/{clean_sha}")
    if not isinstance(build_id, str):
        raise StorageError("build_id for portal prefix must be a string.")
    clean_build_id = build_id.strip().lower()
    if not _SAFE_PORTAL_BUILD_ID_RE.fullmatch(clean_build_id):
        raise StorageError(f"Invalid build_id for portal prefix: {build_id!r}")
    return validate_prefix(f"portals/repo-{repo_id}/{clean_sha}-{clean_build_id}")


def validate_portal_prefix(prefix: str, *, repo_id: int, commit_sha: str) -> str:
    """Validate that a stored or ticketed portal prefix canonically belongs to ``(repo_id, commit_sha)``.

    Accepts both legacy ``portals/repo-{repo_id}/{commit_sha}`` and immutable content-addressed
    ``portals/repo-{repo_id}/{commit_sha}-{build_id}`` prefixes (stripping an optional single trailing ``/``
    and returning the canonical prefix without a trailing ``/``).
    """
    validated = validate_prefix(prefix)
    if not validated or validated.endswith("//"):
        raise StorageError(f"Invalid portal prefix: {prefix!r}")
    cleaned = validated.removesuffix("/")
    base = portal_object_prefix(repo_id=repo_id, commit_sha=commit_sha)
    if cleaned == base:
        return cleaned
    if cleaned.startswith(f"{base}-"):
        build_id = cleaned[len(base) + 1 :]
        if not _SAFE_PORTAL_BUILD_ID_RE.fullmatch(build_id):
            raise StorageError(f"Invalid build_id segment in portal prefix: {prefix!r}")
        canonical = portal_object_prefix(repo_id=repo_id, commit_sha=commit_sha, build_id=build_id)
        if cleaned == canonical:
            return canonical
    raise StorageError(f"Portal prefix {prefix!r} does not match expected prefix for repo {repo_id}@{commit_sha!r}.")


def validate_portal_asset_path(raw_path: str) -> str:
    """Strictly validate a relative static portal asset path, rejecting encoded traversal, backslashes, and null bytes."""
    if not isinstance(raw_path, str) or not raw_path or len(raw_path) > 512:
        raise StorageError("Portal asset path must be a non-empty string up to 512 characters.")
    if raw_path != raw_path.strip():
        raise StorageError("Portal asset path must not have leading or trailing whitespace.")
    if "%" in raw_path:
        # Iteratively decode up to 3 passes purely to classify encoded traversal clearly before rejecting.
        decoded = raw_path
        for _ in range(3):
            nxt = unquote(decoded)
            if nxt == decoded:
                break
            decoded = nxt
        raise StorageError(f"Portal asset path must not contain percent-encoding: {decoded!r}")
    if "\\" in raw_path or "\x00" in raw_path or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_path):
        raise StorageError(f"Portal asset path contains forbidden characters: {raw_path!r}")
    if raw_path.startswith("/") or raw_path.endswith("/"):
        raise StorageError(f"Portal asset path must not start or end with '/': {raw_path!r}")
    segments = raw_path.split("/")
    if len(segments) > 16:
        raise StorageError("Portal asset path exceeds maximum directory depth.")
    for seg in segments:
        if seg in ("", ".", "..") or not _SAFE_PORTAL_SEGMENT_RE.fullmatch(seg):
            raise StorageError(f"Portal asset path contains invalid or traversal segment {seg!r}.")
    return validate_object_key(raw_path)


def portal_object_key(
    *,
    repo_id: int,
    commit_sha: str,
    relative_path: str,
    build_id: str | None = None,
) -> str:
    """Build a validated S3 object key for a single file inside a repository's static Eidos Portal bundle."""
    prefix = portal_object_prefix(repo_id=repo_id, commit_sha=commit_sha, build_id=build_id)
    rel = validate_portal_asset_path(relative_path)
    return validate_object_key(f"{prefix}/{rel}")


def is_immutable_portal_asset(relative_path: str) -> bool:
    """Return True strictly for content-hashed static portal assets under assets/ safe for immutable caching."""
    return bool(_IMMUTABLE_PORTAL_ASSET_RE.fullmatch(relative_path))


class SnapshotStore(Protocol):
    """Async object storage abstraction for compressed snapshots and Harrier ONNX model caches."""

    async def put_object_file(
        self,
        key: str,
        source_path: Path,
        *,
        content_type: str = "application/octet-stream",
        content_sha256: str | None = None,
    ) -> StoredObjectMeta:
        """Upload a local file to key via streaming I/O."""
        ...

    async def put_object_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> StoredObjectMeta:
        """Upload an in-memory bytes payload to key."""
        ...

    def get_object_stream(self, key: str, *, chunk_size: int = 65536) -> AsyncIterator[bytes]:
        """Stream an object's bytes in bounded chunks, raising ObjectNotFoundError if missing."""
        ...

    async def get_object_to_file(self, key: str, dest_path: Path, *, chunk_size: int = 65536) -> StoredObjectMeta:
        """Atomically stream an object into dest_path via a sibling temp file + os.replace."""
        ...

    async def head_object(self, key: str) -> StoredObjectMeta | None:
        """Fetch object metadata without downloading content, returning None if missing."""
        ...

    async def delete_object(self, key: str) -> bool:
        """Delete an object if present; returns True if deleted, False if already absent."""
        ...

    async def list_objects(self, prefix: str = "") -> list[StoredObjectMeta]:
        """List stored objects matching prefix with size and last_modified metadata."""
        ...

    def presign_get_url(
        self,
        key: str,
        *,
        expires_seconds: int = 300,
        response_content_disposition: str | None = None,
        response_content_type: str | None = None,
    ) -> str | None:
        """Return a presigned GET URL when supported by the backend, or None for local filesystem storage."""
        ...

    async def ensure_bucket(self) -> None:
        """Ensure the backing bucket or local root directory exists."""
        ...

    async def sync_prefix_to_dir(self, prefix: str, target_dir: Path) -> int:
        """Sync all objects under prefix into target_dir safely; returns count of downloaded files."""
        ...

    async def check_health(self) -> bool:
        """Return True when the backing storage bucket/directory is reachable."""
        ...

    async def aclose(self) -> None:
        """Release any underlying HTTP connection pools."""
        ...


__all__ = [
    "PORTAL_CONTENT_TYPES",
    "ObjectNotFoundError",
    "SnapshotStore",
    "StorageError",
    "StoredObjectMeta",
    "is_immutable_portal_asset",
    "portal_object_key",
    "portal_object_prefix",
    "snapshot_object_key",
    "validate_object_key",
    "validate_portal_asset_path",
    "validate_portal_prefix",
    "validate_prefix",
]
