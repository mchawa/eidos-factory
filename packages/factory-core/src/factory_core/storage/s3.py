"""Async httpx + AWS SigV4 S3/RustFS SnapshotStore implementation (zero boto3 dependency)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit
from xml.parsers import expat

import httpx

from factory_core.storage.base import (
    ObjectNotFoundError,
    StorageError,
    StoredObjectMeta,
    validate_object_key,
    validate_prefix,
)
from factory_core.storage.sigv4 import (
    EMPTY_PAYLOAD_SHA256,
    SigV4Credentials,
    presign_s3_get_url,
    sign_s3_request,
)

_BUCKET_RE = re.compile(r"\A[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]\Z")
_SHA256_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_UPLOAD_CHUNK_SIZE = 65_536


@dataclass(frozen=True, slots=True)
class S3Config:
    """Configuration for S3SnapshotStore targeting RustFS (:9000), AWS S3, GCS, or Cloudflare R2."""

    endpoint_url: str
    bucket: str
    access_key_id: str
    secret_access_key: str = field(repr=False)
    region: str = "us-east-1"
    force_path_style: bool = True
    public_endpoint_url: str | None = None
    session_token: str | None = field(default=None, repr=False)
    timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        parsed = urlsplit(self.endpoint_url.strip())
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            raise StorageError(f"Invalid S3 endpoint_url: {self.endpoint_url!r}")
        if self.public_endpoint_url is not None and self.public_endpoint_url.strip():
            pub = urlsplit(self.public_endpoint_url.strip())
            if pub.scheme.lower() not in ("http", "https") or not pub.hostname:
                raise StorageError(f"Invalid S3 public_endpoint_url: {self.public_endpoint_url!r}")
        if not _BUCKET_RE.fullmatch(self.bucket.strip()):
            raise StorageError(f"Invalid S3 bucket name: {self.bucket!r}")
        if not self.access_key_id.strip() or not self.secret_access_key.strip():
            raise StorageError("S3 access_key_id and secret_access_key must be non-empty.")
        if not self.region.strip():
            raise StorageError("S3 region must be non-empty.")


def _parse_iso_datetime(value: str) -> datetime | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_http_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value.strip())
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_list_objects_v2_xml(payload: bytes) -> tuple[list[StoredObjectMeta], bool, str | None]:
    """Parse S3 ListObjectsV2 XML safely using expat with DTD/entity declarations forbidden."""
    items: list[StoredObjectMeta] = []
    is_truncated = False
    next_token: str | None = None

    stack: list[str] = []
    buf: list[str] = []
    current: dict[str, str] | None = None

    def _forbid_entity(*_args: object) -> None:
        raise StorageError("Forbidden XML entity/DTD declaration in S3 ListObjectsV2 response.")

    def _start(name: str, _attrs: dict[str, str]) -> None:
        nonlocal current
        local = name.rsplit(" ", 1)[-1]
        stack.append(local)
        buf.clear()
        if local == "Contents":
            current = {}

    def _char(data: str) -> None:
        buf.append(data)

    def _end(name: str) -> None:
        nonlocal current, is_truncated, next_token
        local = name.rsplit(" ", 1)[-1]
        text_val = "".join(buf).strip()
        buf.clear()
        if stack:
            stack.pop()
        if local == "Contents" and current is not None:
            key = current.get("Key", "")
            if key:
                try:
                    size = int(current.get("Size", "0"))
                except ValueError:
                    size = 0
                etag_raw = current.get("ETag")
                items.append(
                    StoredObjectMeta(
                        key=key,
                        size_bytes=max(0, size),
                        last_modified=_parse_iso_datetime(current.get("LastModified", "")),
                        etag=etag_raw.strip('"') if etag_raw else None,
                    )
                )
            current = None
        elif current is not None and local in ("Key", "Size", "LastModified", "ETag"):
            current[local] = text_val
        elif current is None:
            if local == "IsTruncated":
                is_truncated = text_val.lower() == "true"
            elif local == "NextContinuationToken" and text_val:
                next_token = text_val

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.EntityDeclHandler = _forbid_entity
    parser.UnparsedEntityDeclHandler = _forbid_entity
    parser.StartDoctypeDeclHandler = _forbid_entity
    parser.StartElementHandler = _start
    parser.CharacterDataHandler = _char
    parser.EndElementHandler = _end
    try:
        parser.Parse(payload, True)
    except expat.ExpatError as exc:
        raise StorageError(f"Invalid S3 ListObjectsV2 XML response: {exc}") from exc
    return items, is_truncated, next_token


def _hash_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_UPLOAD_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


async def _iter_file_chunks(path: Path, chunk_size: int = _UPLOAD_CHUNK_SIZE) -> AsyncIterator[bytes]:
    def _read_chunk(fh: Any) -> bytes:
        return fh.read(chunk_size)

    with path.open("rb") as fh:
        while True:
            chunk = await asyncio.to_thread(_read_chunk, fh)
            if not chunk:
                break
            yield chunk


class S3SnapshotStore:
    """Async S3-compatible SnapshotStore using httpx + AWS SigV4 (path-style default for RustFS :9000)."""

    def __init__(
        self,
        config: S3Config,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._credentials = SigV4Credentials(
            access_key_id=config.access_key_id.strip(),
            secret_access_key=config.secret_access_key.strip(),
            region=config.region.strip(),
            session_token=config.session_token,
        )
        self._http_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._owned_loop: asyncio.AbstractEventLoop | None = None

    @property
    def config(self) -> S3Config:
        return self._config

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        loop = asyncio.get_running_loop()
        if self._owned_client is None or self._owned_client.is_closed or self._owned_loop is not loop:
            self._owned_client = httpx.AsyncClient(timeout=self._config.timeout_seconds)
            self._owned_loop = loop
        return self._owned_client

    async def aclose(self) -> None:
        if self._owned_client is not None and not self._owned_client.is_closed:
            await self._owned_client.aclose()
        self._owned_client = None
        self._owned_loop = None

    def _build_url(self, key: str | None = None, *, use_public_endpoint: bool = False, query: str = "") -> str:
        raw_base = (
            self._config.public_endpoint_url
            if (use_public_endpoint and self._config.public_endpoint_url)
            else self._config.endpoint_url
        ).strip()
        parsed = urlsplit(raw_base)
        base_path = parsed.path.rstrip("/")
        bucket = self._config.bucket.strip()
        encoded_key = "/".join(quote(seg, safe="-_.~") for seg in key.split("/")) if key else ""

        if self._config.force_path_style:
            path = f"{base_path}/{bucket}/{encoded_key}" if encoded_key else f"{base_path}/{bucket}"
            netloc = parsed.netloc
        else:
            host = parsed.hostname or ""
            port_part = f":{parsed.port}" if parsed.port is not None else ""
            netloc = f"{bucket}.{host}{port_part}"
            path = f"{base_path}/{encoded_key}" if encoded_key else (base_path or "/")
        return urlunsplit((parsed.scheme, netloc, path, query, ""))

    async def put_object_file(
        self,
        key: str,
        source_path: Path,
        *,
        content_type: str = "application/octet-stream",
        content_sha256: str | None = None,
    ) -> StoredObjectMeta:
        norm_key = validate_object_key(key)
        if not source_path.is_file():
            raise StorageError(f"Source file not found for upload: {source_path}")
        file_size = source_path.stat().st_size
        if content_sha256 is not None:
            payload_sha = content_sha256.strip().lower()
            if not _SHA256_HEX_RE.fullmatch(payload_sha):
                raise StorageError("content_sha256 must be a 64-character SHA-256 hex digest.")
        else:
            payload_sha = await asyncio.to_thread(_hash_file_sha256, source_path)

        url = self._build_url(norm_key)
        headers = sign_s3_request(
            "PUT",
            url,
            credentials=self._credentials,
            headers={"Content-Type": content_type, "Content-Length": str(file_size)},
            payload_sha256=payload_sha,
        )
        client = self._get_client()
        try:
            response = await client.put(url, headers=headers, content=_iter_file_chunks(source_path))
        except httpx.HTTPError as exc:
            raise StorageError(f"S3 PUT failed for '{norm_key}': {exc}") from exc
        if response.status_code not in (200, 201, 204):
            raise StorageError(f"S3 PUT '{norm_key}' returned HTTP {response.status_code}: {response.text[:300]}")
        etag_raw = response.headers.get("etag")
        return StoredObjectMeta(
            key=norm_key,
            size_bytes=file_size,
            last_modified=datetime.now(UTC),
            etag=etag_raw.strip('"') if etag_raw else None,
            content_type=content_type,
        )

    async def put_object_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> StoredObjectMeta:
        norm_key = validate_object_key(key)
        payload_sha = hashlib.sha256(data).hexdigest()
        url = self._build_url(norm_key)
        headers = sign_s3_request(
            "PUT",
            url,
            credentials=self._credentials,
            headers={"Content-Type": content_type, "Content-Length": str(len(data))},
            payload_sha256=payload_sha,
        )
        client = self._get_client()
        try:
            response = await client.put(url, headers=headers, content=data)
        except httpx.HTTPError as exc:
            raise StorageError(f"S3 PUT failed for '{norm_key}': {exc}") from exc
        if response.status_code not in (200, 201, 204):
            raise StorageError(f"S3 PUT '{norm_key}' returned HTTP {response.status_code}: {response.text[:300]}")
        etag_raw = response.headers.get("etag")
        return StoredObjectMeta(
            key=norm_key,
            size_bytes=len(data),
            last_modified=datetime.now(UTC),
            etag=etag_raw.strip('"') if etag_raw else None,
            content_type=content_type,
        )

    async def get_object_stream(self, key: str, *, chunk_size: int = 65536) -> AsyncIterator[bytes]:
        norm_key = validate_object_key(key)
        url = self._build_url(norm_key)
        headers = sign_s3_request("GET", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
        client = self._get_client()
        try:
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code == 404:
                    raise ObjectNotFoundError(f"S3 object not found: '{norm_key}'")
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")[:300]
                    raise StorageError(f"S3 GET '{norm_key}' returned HTTP {response.status_code}: {body}")
                async for chunk in response.aiter_bytes(chunk_size=chunk_size):
                    yield chunk
        except (ObjectNotFoundError, StorageError):
            raise
        except httpx.HTTPError as exc:
            raise StorageError(f"S3 GET stream failed for '{norm_key}': {exc}") from exc

    async def get_object_to_file(self, key: str, dest_path: Path, *, chunk_size: int = 65536) -> StoredObjectMeta:
        norm_key = validate_object_key(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, prefix=".s3-dl-")
        tmp_path = Path(tmp_name)
        total = 0
        try:
            with os.fdopen(fd, "wb") as fh:
                async for chunk in self.get_object_stream(norm_key, chunk_size=chunk_size):
                    fh.write(chunk)
                    total += len(chunk)
            os.replace(tmp_path, dest_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        return StoredObjectMeta(key=norm_key, size_bytes=total, last_modified=datetime.now(UTC))

    async def head_object(self, key: str) -> StoredObjectMeta | None:
        norm_key = validate_object_key(key)
        url = self._build_url(norm_key)
        headers = sign_s3_request("HEAD", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
        client = self._get_client()
        try:
            response = await client.head(url, headers=headers)
        except httpx.HTTPError as exc:
            raise StorageError(f"S3 HEAD failed for '{norm_key}': {exc}") from exc
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise StorageError(f"S3 HEAD '{norm_key}' returned HTTP {response.status_code}")
        raw_len = response.headers.get("content-length", "0")
        try:
            size = int(raw_len)
        except ValueError:
            size = 0
        etag_raw = response.headers.get("etag")
        return StoredObjectMeta(
            key=norm_key,
            size_bytes=max(0, size),
            last_modified=_parse_http_datetime(response.headers.get("last-modified")),
            etag=etag_raw.strip('"') if etag_raw else None,
            content_type=response.headers.get("content-type"),
        )

    async def delete_object(self, key: str) -> bool:
        norm_key = validate_object_key(key)
        url = self._build_url(norm_key)
        headers = sign_s3_request("DELETE", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
        client = self._get_client()
        try:
            response = await client.delete(url, headers=headers)
        except httpx.HTTPError as exc:
            raise StorageError(f"S3 DELETE failed for '{norm_key}': {exc}") from exc
        if response.status_code == 404:
            return False
        if response.status_code in (200, 204):
            return True
        raise StorageError(f"S3 DELETE '{norm_key}' returned HTTP {response.status_code}: {response.text[:300]}")

    async def list_objects(self, prefix: str = "") -> list[StoredObjectMeta]:
        clean_prefix = validate_prefix(prefix)
        results: list[StoredObjectMeta] = []
        continuation_token: str | None = None
        client = self._get_client()

        while True:
            q_parts = ["list-type=2"]
            if clean_prefix:
                q_parts.append(f"prefix={quote(clean_prefix, safe='-_.~')}")
            if continuation_token:
                q_parts.append(f"continuation-token={quote(continuation_token, safe='-_.~')}")
            url = self._build_url(None, query="&".join(q_parts))
            headers = sign_s3_request("GET", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
            try:
                response = await client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                raise StorageError(f"S3 ListObjectsV2 failed for prefix '{clean_prefix}': {exc}") from exc
            if response.status_code >= 400:
                raise StorageError(f"S3 ListObjectsV2 returned HTTP {response.status_code}: {response.text[:300]}")
            page_items, is_truncated, next_token = _parse_list_objects_v2_xml(response.content)
            results.extend(page_items)
            if not is_truncated or not next_token:
                break
            continuation_token = next_token

        results.sort(key=lambda m: m.key)
        return results

    def presign_get_url(
        self,
        key: str,
        *,
        expires_seconds: int = 300,
        response_content_disposition: str | None = None,
        response_content_type: str | None = None,
    ) -> str:
        norm_key = validate_object_key(key)
        url = self._build_url(norm_key, use_public_endpoint=True)
        extra: dict[str, str] = {}
        if response_content_disposition:
            extra["response-content-disposition"] = response_content_disposition
        if response_content_type:
            extra["response-content-type"] = response_content_type
        return presign_s3_get_url(
            url,
            credentials=self._credentials,
            expires_seconds=expires_seconds,
            extra_query_params=extra or None,
        )

    async def ensure_bucket(self) -> None:
        url = self._build_url(None)
        head_headers = sign_s3_request("HEAD", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
        client = self._get_client()
        try:
            head_resp = await client.head(url, headers=head_headers)
        except httpx.HTTPError as exc:
            raise StorageError(f"S3 HEAD bucket '{self._config.bucket}' failed: {exc}") from exc
        if head_resp.status_code == 200:
            return
        if head_resp.status_code not in (404, 400):
            raise StorageError(f"S3 HEAD bucket '{self._config.bucket}' returned HTTP {head_resp.status_code}")
        put_headers = sign_s3_request("PUT", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
        try:
            put_resp = await client.put(url, headers=put_headers)
        except httpx.HTTPError as exc:
            raise StorageError(f"S3 PUT bucket '{self._config.bucket}' failed: {exc}") from exc
        if put_resp.status_code not in (200, 204, 409):
            raise StorageError(
                f"S3 PUT bucket '{self._config.bucket}' returned HTTP {put_resp.status_code}: {put_resp.text[:300]}"
            )

    async def sync_prefix_to_dir(self, prefix: str, target_dir: Path) -> int:
        clean_prefix = validate_prefix(prefix)
        strip_prefix = clean_prefix if clean_prefix.endswith("/") or not clean_prefix else f"{clean_prefix}/"
        target_root = target_dir.resolve()
        target_root.mkdir(parents=True, exist_ok=True)
        objects = await self.list_objects(clean_prefix)
        downloaded = 0
        for obj in objects:
            if obj.key.endswith("/"):
                continue
            rel = obj.key[len(strip_prefix) :] if strip_prefix and obj.key.startswith(strip_prefix) else obj.key
            rel = validate_object_key(rel)
            dest = (target_root / rel).resolve()
            if not dest.is_relative_to(target_root):
                raise StorageError(f"Refusing to sync object outside target directory: {obj.key!r}")
            if dest.is_file() and dest.stat().st_size == obj.size_bytes:
                continue
            await self.get_object_to_file(obj.key, dest)
            downloaded += 1
        return downloaded

    async def check_health(self, *, timeout_seconds: float | None = None) -> bool:
        url = self._build_url(None)
        headers = sign_s3_request("HEAD", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
        client = self._get_client()
        probe_timeout = timeout_seconds if timeout_seconds is not None else min(self._config.timeout_seconds, 5.0)
        try:
            response = await client.head(url, headers=headers, timeout=probe_timeout)
            return response.status_code == 200
        except httpx.HTTPError:
            return False


__all__ = ["S3Config", "S3SnapshotStore"]
