"""Local filesystem SnapshotStore implementation for unit tests and single-node local development."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

from factory_core.storage.base import (
    ObjectNotFoundError,
    StorageError,
    StoredObjectMeta,
    validate_object_key,
    validate_prefix,
)


def _is_already_synced(path: Path, expected_size: int) -> bool:
    return path.is_file() and path.stat().st_size == expected_size


class FilesystemSnapshotStore:
    """Path-traversal-safe local filesystem implementation of SnapshotStore."""

    def __init__(self, root_dir: Path) -> None:
        self._root_dir = root_dir.resolve()

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    def _resolve_key_path(self, key: str) -> tuple[str, Path]:
        norm_key = validate_object_key(key)
        target = (self._root_dir / norm_key).resolve()
        if not target.is_relative_to(self._root_dir):
            raise StorageError(f"Object key escapes storage root: {key!r}")
        return norm_key, target

    async def put_object_file(
        self,
        key: str,
        source_path: Path,
        *,
        content_type: str = "application/octet-stream",
        content_sha256: str | None = None,
    ) -> StoredObjectMeta:
        del content_sha256
        norm_key, target = self._resolve_key_path(key)
        if not source_path.is_file():
            raise StorageError(f"Source file not found: {source_path}")
        target.parent.mkdir(parents=True, exist_ok=True)

        def _copy_atomic() -> tuple[int, str, datetime]:
            fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".fs-put-")
            tmp_path = Path(tmp_name)
            digest = hashlib.sha256()
            size = 0
            try:
                with source_path.open("rb") as src, os.fdopen(fd, "wb") as dst:
                    while chunk := src.read(65536):
                        dst.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                os.replace(tmp_path, target)
            except BaseException:
                tmp_path.unlink(missing_ok=True)
                raise
            st = target.stat()
            return size, digest.hexdigest(), datetime.fromtimestamp(st.st_mtime, tz=UTC)

        size, etag, mtime = await asyncio.to_thread(_copy_atomic)
        return StoredObjectMeta(
            key=norm_key,
            size_bytes=size,
            last_modified=mtime,
            etag=etag,
            content_type=content_type,
        )

    async def put_object_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> StoredObjectMeta:
        norm_key, target = self._resolve_key_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)

        def _write_atomic() -> datetime:
            fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".fs-put-")
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as dst:
                    dst.write(data)
                os.replace(tmp_path, target)
            except BaseException:
                tmp_path.unlink(missing_ok=True)
                raise
            return datetime.fromtimestamp(target.stat().st_mtime, tz=UTC)

        mtime = await asyncio.to_thread(_write_atomic)
        return StoredObjectMeta(
            key=norm_key,
            size_bytes=len(data),
            last_modified=mtime,
            etag=hashlib.sha256(data).hexdigest(),
            content_type=content_type,
        )

    async def get_object_stream(self, key: str, *, chunk_size: int = 65536) -> AsyncIterator[bytes]:
        norm_key, target = self._resolve_key_path(key)
        if not target.is_file():
            raise ObjectNotFoundError(f"Object not found: '{norm_key}'")
        with target.open("rb") as fh:
            while True:
                chunk = await asyncio.to_thread(fh.read, chunk_size)
                if not chunk:
                    break
                yield chunk

    async def get_object_to_file(self, key: str, dest_path: Path, *, chunk_size: int = 65536) -> StoredObjectMeta:
        del chunk_size
        norm_key, target = self._resolve_key_path(key)
        if not target.is_file():
            raise ObjectNotFoundError(f"Object not found: '{norm_key}'")
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        def _copy() -> int:
            fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, prefix=".fs-get-")
            tmp_path = Path(tmp_name)
            try:
                os.close(fd)
                shutil.copyfile(target, tmp_path)
                os.replace(tmp_path, dest_path)
            except BaseException:
                tmp_path.unlink(missing_ok=True)
                raise
            return dest_path.stat().st_size

        size = await asyncio.to_thread(_copy)
        return StoredObjectMeta(key=norm_key, size_bytes=size, last_modified=datetime.now(UTC))

    async def head_object(self, key: str) -> StoredObjectMeta | None:
        norm_key, target = self._resolve_key_path(key)
        if not target.is_file():
            return None
        st = target.stat()
        return StoredObjectMeta(
            key=norm_key,
            size_bytes=st.st_size,
            last_modified=datetime.fromtimestamp(st.st_mtime, tz=UTC),
        )

    async def delete_object(self, key: str) -> bool:
        _, target = self._resolve_key_path(key)
        if not target.is_file():
            return False
        target.unlink()
        # Clean up empty parent directories up to root_dir.
        parent = target.parent
        while parent != self._root_dir and parent.is_relative_to(self._root_dir):
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
        return True

    async def list_objects(self, prefix: str = "") -> list[StoredObjectMeta]:
        clean_prefix = validate_prefix(prefix)
        if not self._root_dir.is_dir():
            return []
        results: list[StoredObjectMeta] = []
        for path in sorted(self._root_dir.rglob("*")):
            if not path.is_file() or path.name.startswith(".fs-"):
                continue
            rel = path.relative_to(self._root_dir).as_posix()
            if clean_prefix and not rel.startswith(clean_prefix):
                continue
            st = path.stat()
            results.append(
                StoredObjectMeta(
                    key=rel,
                    size_bytes=st.st_size,
                    last_modified=datetime.fromtimestamp(st.st_mtime, tz=UTC),
                )
            )
        results.sort(key=lambda m: m.key)
        return results

    def presign_get_url(
        self,
        key: str,
        *,
        expires_seconds: int = 300,
        response_content_disposition: str | None = None,
        response_content_type: str | None = None,
    ) -> str | None:
        validate_object_key(key)
        del expires_seconds, response_content_disposition, response_content_type
        return None

    async def ensure_bucket(self) -> None:
        self._root_dir.mkdir(parents=True, exist_ok=True)

    async def sync_prefix_to_dir(self, prefix: str, target_dir: Path) -> int:
        clean_prefix = validate_prefix(prefix)
        list_prefix = clean_prefix if (not clean_prefix or clean_prefix.endswith("/")) else f"{clean_prefix}/"
        target_root = target_dir.resolve()
        await asyncio.to_thread(target_root.mkdir, parents=True, exist_ok=True)
        objects = await self.list_objects(list_prefix)
        copied = 0
        for obj in objects:
            if obj.key.endswith("/"):
                continue
            if list_prefix:
                if not obj.key.startswith(list_prefix):
                    continue
                rel = obj.key[len(list_prefix) :]
            else:
                rel = obj.key
            rel = validate_object_key(rel)
            dest = (target_root / rel).resolve()
            if not dest.is_relative_to(target_root):
                raise StorageError(f"Refusing to sync object outside target directory: {obj.key!r}")
            if await asyncio.to_thread(_is_already_synced, dest, obj.size_bytes):
                continue
            await self.get_object_to_file(obj.key, dest)
            copied += 1
        return copied

    async def check_health(self) -> bool:
        try:
            self._root_dir.mkdir(parents=True, exist_ok=True)
            return self._root_dir.is_dir()
        except OSError:
            return False

    async def aclose(self) -> None:
        return None


__all__ = ["FilesystemSnapshotStore"]
