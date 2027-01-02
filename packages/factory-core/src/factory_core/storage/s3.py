"""Async httpx + AWS SigV4 S3/RustFS SnapshotStore implementation (zero boto3 dependency)."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import math
import os
import re
import secrets
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote, urlsplit, urlunsplit
from xml.parsers import expat
from xml.sax.saxutils import escape as xml_escape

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
_REGION_RE = re.compile(r"\A[a-zA-Z0-9._-]{1,64}\Z")
_SHA256_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_UPLOAD_CHUNK_SIZE = 65_536
_TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_S3_MAX_MULTIPART_PARTS = 10_000
DEFAULT_S3_TIMEOUT_SECONDS: float = 60.0
DEFAULT_S3_MAX_RETRIES: int = 3
DEFAULT_S3_MULTIPART_THRESHOLD_BYTES: int = 64 * 1024 * 1024
DEFAULT_S3_MULTIPART_PART_SIZE_BYTES: int = 16 * 1024 * 1024
DEFAULT_S3_MAX_LIST_PAGES: int = 1000
DEFAULT_S3_MAX_LIST_OBJECTS: int = 100_000


def _parse_bool_env(raw: str | None, *, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_float_env(raw: str | None, *, name: str, default: float) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip())
    except ValueError as exc:
        raise StorageError(f"Invalid {name} value: {raw!r}") from exc
    if not math.isfinite(val) or val <= 0:
        raise StorageError(f"{name} must be a positive finite number.")
    return val


def _parse_int_env(raw: str | None, *, name: str, default: int, min_value: int, max_value: int | None = None) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise StorageError(f"Invalid {name} value: {raw!r}") from exc
    if val < min_value or (max_value is not None and val > max_value):
        bound = f"between {min_value} and {max_value}" if max_value is not None else f">= {min_value}"
        raise StorageError(f"{name} must be an integer {bound}.")
    return val


def _is_ip_literal(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return False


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
    timeout_seconds: float = DEFAULT_S3_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_S3_MAX_RETRIES
    retry_base_delay_seconds: float = 0.1
    retry_max_delay_seconds: float = 5.0
    multipart_threshold_bytes: int = DEFAULT_S3_MULTIPART_THRESHOLD_BYTES
    multipart_part_size_bytes: int = DEFAULT_S3_MULTIPART_PART_SIZE_BYTES
    max_list_pages: int = DEFAULT_S3_MAX_LIST_PAGES
    max_list_objects: int = DEFAULT_S3_MAX_LIST_OBJECTS
    auto_create_bucket: bool = True
    skip_bucket_ensure: bool = False

    def __post_init__(self) -> None:
        try:
            parsed = urlsplit(self.endpoint_url.strip())
            ep_port = parsed.port
        except ValueError as exc:
            raise StorageError(f"Invalid S3 endpoint_url: {self.endpoint_url!r}") from exc
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            raise StorageError(f"Invalid S3 endpoint_url: {self.endpoint_url!r}")
        if ep_port is not None and not (1 <= ep_port <= 65535):
            raise StorageError(f"Invalid S3 endpoint_url port: {self.endpoint_url!r}")

        if self.public_endpoint_url is not None and self.public_endpoint_url.strip():
            try:
                pub = urlsplit(self.public_endpoint_url.strip())
                pub_port = pub.port
            except ValueError as exc:
                raise StorageError(f"Invalid S3 public_endpoint_url: {self.public_endpoint_url!r}") from exc
            if pub.scheme.lower() not in ("http", "https") or not pub.hostname:
                raise StorageError(f"Invalid S3 public_endpoint_url: {self.public_endpoint_url!r}")
            if pub_port is not None and not (1 <= pub_port <= 65535):
                raise StorageError(f"Invalid S3 public_endpoint_url port: {self.public_endpoint_url!r}")

        if not _BUCKET_RE.fullmatch(self.bucket.strip()):
            raise StorageError(f"Invalid S3 bucket name: {self.bucket!r}")
        if not self.access_key_id.strip() or not self.secret_access_key.strip():
            raise StorageError("S3 access_key_id and secret_access_key must be non-empty.")
        clean_region = self.region.strip()
        if not clean_region or not _REGION_RE.fullmatch(clean_region):
            raise StorageError(f"Invalid S3 region: {self.region!r}")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise StorageError("S3 timeout_seconds must be a positive finite number.")
        if isinstance(self.max_retries, bool) or not (0 <= self.max_retries <= 10):
            raise StorageError("S3 max_retries must be between 0 and 10.")
        if not math.isfinite(self.retry_base_delay_seconds) or self.retry_base_delay_seconds < 0:
            raise StorageError("S3 retry_base_delay_seconds must be a finite non-negative number.")
        if not math.isfinite(self.retry_max_delay_seconds) or self.retry_max_delay_seconds < 0:
            raise StorageError("S3 retry_max_delay_seconds must be a finite non-negative number.")
        if isinstance(self.multipart_threshold_bytes, bool) or self.multipart_threshold_bytes < 1:
            raise StorageError("S3 multipart_threshold_bytes must be >= 1.")
        if isinstance(self.multipart_part_size_bytes, bool) or self.multipart_part_size_bytes < 1:
            raise StorageError("S3 multipart_part_size_bytes must be >= 1.")
        if isinstance(self.max_list_pages, bool) or self.max_list_pages < 1:
            raise StorageError("S3 max_list_pages must be >= 1.")
        if isinstance(self.max_list_objects, bool) or self.max_list_objects < 1:
            raise StorageError("S3 max_list_objects must be >= 1.")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> S3Config:
        """Build an S3Config from canonical S3_* and SKIP_BUCKET_ENSURE environment variables."""
        source = os.environ if env is None else env
        endpoint_url = source.get("S3_ENDPOINT_URL", "").strip()
        bucket = source.get("S3_BUCKET", "").strip()
        access_key_id = source.get("S3_ACCESS_KEY_ID", "").strip()
        secret_access_key = source.get("S3_SECRET_ACCESS_KEY", "").strip()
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

        region = source.get("S3_REGION", "").strip() or "us-east-1"
        force_path_style = _parse_bool_env(source.get("S3_FORCE_PATH_STYLE"), default=True)
        public_endpoint_url = source.get("S3_PUBLIC_ENDPOINT_URL", "").strip() or None
        session_token = source.get("S3_SESSION_TOKEN", "").strip() or None
        timeout_seconds = _parse_float_env(
            source.get("S3_TIMEOUT_SECONDS"),
            name="S3_TIMEOUT_SECONDS",
            default=DEFAULT_S3_TIMEOUT_SECONDS,
        )
        max_retries = _parse_int_env(
            source.get("S3_MAX_RETRIES"),
            name="S3_MAX_RETRIES",
            default=DEFAULT_S3_MAX_RETRIES,
            min_value=0,
            max_value=10,
        )
        multipart_threshold_bytes = _parse_int_env(
            source.get("S3_MULTIPART_THRESHOLD_BYTES"),
            name="S3_MULTIPART_THRESHOLD_BYTES",
            default=DEFAULT_S3_MULTIPART_THRESHOLD_BYTES,
            min_value=1,
        )
        multipart_part_size_bytes = _parse_int_env(
            source.get("S3_MULTIPART_PART_SIZE_BYTES"),
            name="S3_MULTIPART_PART_SIZE_BYTES",
            default=DEFAULT_S3_MULTIPART_PART_SIZE_BYTES,
            min_value=1,
        )
        max_list_pages = _parse_int_env(
            source.get("S3_MAX_LIST_PAGES"),
            name="S3_MAX_LIST_PAGES",
            default=DEFAULT_S3_MAX_LIST_PAGES,
            min_value=1,
        )
        max_list_objects = _parse_int_env(
            source.get("S3_MAX_LIST_OBJECTS"),
            name="S3_MAX_LIST_OBJECTS",
            default=DEFAULT_S3_MAX_LIST_OBJECTS,
            min_value=1,
        )
        auto_create_bucket = _parse_bool_env(source.get("S3_AUTO_CREATE_BUCKET"), default=True)
        skip_bucket_ensure = _parse_bool_env(source.get("SKIP_BUCKET_ENSURE"), default=False)
        return cls(
            endpoint_url=endpoint_url,
            bucket=bucket,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            region=region,
            force_path_style=force_path_style,
            public_endpoint_url=public_endpoint_url,
            session_token=session_token,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            multipart_threshold_bytes=multipart_threshold_bytes,
            multipart_part_size_bytes=multipart_part_size_bytes,
            max_list_pages=max_list_pages,
            max_list_objects=max_list_objects,
            auto_create_bucket=auto_create_bucket,
            skip_bucket_ensure=skip_bucket_ensure,
        )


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


def _forbid_xml_entity(*_args: object) -> None:
    raise StorageError("Forbidden XML entity/DTD declaration in S3 XML response.")


def _parse_list_objects_v2_xml(payload: bytes) -> tuple[list[StoredObjectMeta], bool, str | None]:
    """Parse S3 ListObjectsV2 XML safely using expat with DTD/entity declarations forbidden."""
    items: list[StoredObjectMeta] = []
    is_truncated = False
    next_token: str | None = None

    stack: list[str] = []
    buf: list[str] = []
    current: dict[str, str] | None = None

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
    parser.EntityDeclHandler = _forbid_xml_entity
    parser.UnparsedEntityDeclHandler = _forbid_xml_entity
    parser.StartDoctypeDeclHandler = _forbid_xml_entity
    parser.StartElementHandler = _start
    parser.CharacterDataHandler = _char
    parser.EndElementHandler = _end
    try:
        parser.Parse(payload, True)
    except expat.ExpatError as exc:
        raise StorageError(f"Invalid S3 ListObjectsV2 XML response: {exc}") from exc
    return items, is_truncated, next_token


def _parse_s3_xml_fields(payload: bytes, *, allow_malformed: bool = False) -> tuple[str | None, dict[str, str]]:
    """Parse shallow S3 XML response elements (e.g. Error, InitiateMultipartUploadResult, CompleteMultipartUploadResult)."""
    if not payload or not payload.strip():
        return None, {}
    root_tag: str | None = None
    fields: dict[str, str] = {}
    buf: list[str] = []

    def _start(name: str, _attrs: dict[str, str]) -> None:
        nonlocal root_tag
        local = name.rsplit(" ", 1)[-1]
        if root_tag is None:
            root_tag = local
        buf.clear()

    def _char(data: str) -> None:
        buf.append(data)

    def _end(name: str) -> None:
        local = name.rsplit(" ", 1)[-1]
        text_val = "".join(buf).strip()
        buf.clear()
        if text_val and local not in fields:
            fields[local] = text_val

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.EntityDeclHandler = _forbid_xml_entity
    parser.UnparsedEntityDeclHandler = _forbid_xml_entity
    parser.StartDoctypeDeclHandler = _forbid_xml_entity
    parser.StartElementHandler = _start
    parser.CharacterDataHandler = _char
    parser.EndElementHandler = _end
    try:
        parser.Parse(payload, True)
    except expat.ExpatError as exc:
        if allow_malformed:
            return None, {}
        raise StorageError(f"Invalid S3 XML response: {exc}") from exc
    return root_tag, fields


def _parse_s3_error_code(payload: bytes) -> str | None:
    root_tag, fields = _parse_s3_xml_fields(payload, allow_malformed=True)
    if root_tag == "Error" or "Code" in fields:
        return fields.get("Code")
    return None


def _hash_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_UPLOAD_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _stat_source_file(path: Path) -> int:
    if not path.is_file():
        raise StorageError(f"Source file not found for upload: {path}")
    return path.stat().st_size


def _read_exact_part(fh: Any, part_size: int) -> bytes:
    buf = bytearray()
    remaining = part_size
    while remaining > 0:
        chunk = fh.read(min(remaining, _UPLOAD_CHUNK_SIZE))
        if not chunk:
            break
        buf.extend(chunk)
        remaining -= len(chunk)
    return bytes(buf)


def _open_rb(path: Path) -> BinaryIO:
    return path.open("rb")


def _is_already_synced(path: Path, expected_size: int) -> bool:
    return path.is_file() and path.stat().st_size == expected_size


async def _iter_file_chunks(path: Path, chunk_size: int = _UPLOAD_CHUNK_SIZE) -> AsyncIterator[bytes]:
    fh = await asyncio.to_thread(_open_rb, path)
    try:
        while True:
            chunk = await asyncio.to_thread(fh.read, chunk_size)
            if not chunk:
                break
            yield chunk
    finally:
        await asyncio.to_thread(fh.close)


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

    def _retry_delay(self, attempt: int) -> float:
        base = self._config.retry_base_delay_seconds
        if base <= 0:
            return 0.0
        capped = min(self._config.retry_max_delay_seconds, base * (2**attempt))
        jitter = capped * 0.25 * (secrets.randbelow(1000) / 1000.0)
        return capped + jitter

    async def _send_with_retry(
        self,
        method: str,
        url: str,
        *,
        operation: str,
        extra_headers: Mapping[str, str] | None = None,
        payload_sha256: str = EMPTY_PAYLOAD_SHA256,
        content_factory: Callable[[], bytes | AsyncIterator[bytes] | None] | None = None,
    ) -> httpx.Response:
        client = self._get_client()
        max_retries = self._config.max_retries
        for attempt in range(max_retries + 1):
            headers = sign_s3_request(
                method,
                url,
                credentials=self._credentials,
                headers=extra_headers,
                payload_sha256=payload_sha256,
            )
            content = content_factory() if content_factory is not None else None
            try:
                response = await client.request(method, url, headers=headers, content=content)
            except httpx.TransportError as exc:
                if attempt < max_retries:
                    await asyncio.sleep(self._retry_delay(attempt))
                    continue
                raise StorageError(f"{operation} failed: {exc}") from exc
            except httpx.HTTPError as exc:
                raise StorageError(f"{operation} failed: {exc}") from exc

            if response.status_code in _TRANSIENT_STATUS_CODES and attempt < max_retries:
                await asyncio.sleep(self._retry_delay(attempt))
                continue
            return response
        raise StorageError(f"{operation} exhausted retries.")  # pragma: no cover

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
        host = parsed.hostname or ""
        port_part = f":{parsed.port}" if parsed.port is not None else ""
        is_ip = _is_ip_literal(host)

        if self._config.force_path_style or is_ip:
            formatted_host = f"[{host}]" if (":" in host and not host.startswith("[")) else host
            netloc = f"{formatted_host}{port_part}"
            path = f"{base_path}/{bucket}/{encoded_key}" if encoded_key else f"{base_path}/{bucket}"
        else:
            netloc = f"{bucket}.{host}{port_part}"
            path = f"{base_path}/{encoded_key}" if encoded_key else (base_path or "/")
        return urlunsplit((parsed.scheme, netloc, path, query, ""))

    async def _initiate_multipart_upload(self, norm_key: str, *, content_type: str) -> str:
        url = self._build_url(norm_key, query="uploads=")
        response = await self._send_with_retry(
            "POST",
            url,
            operation=f"S3 InitiateMultipartUpload '{norm_key}'",
            extra_headers={"Content-Type": content_type},
            payload_sha256=EMPTY_PAYLOAD_SHA256,
        )
        if response.status_code not in (200, 201):
            raise StorageError(
                f"S3 InitiateMultipartUpload '{norm_key}' returned HTTP {response.status_code}: {response.text[:300]}"
            )
        _root, fields = _parse_s3_xml_fields(response.content)
        upload_id = fields.get("UploadId", "").strip()
        if not upload_id:
            raise StorageError(f"S3 InitiateMultipartUpload '{norm_key}' response missing UploadId.")
        return upload_id

    async def _upload_multipart_part(
        self,
        norm_key: str,
        *,
        upload_id: str,
        part_number: int,
        part_bytes: bytes,
    ) -> str:
        encoded_uid = quote(upload_id, safe="-_.~")
        url = self._build_url(norm_key, query=f"partNumber={part_number}&uploadId={encoded_uid}")
        part_sha = hashlib.sha256(part_bytes).hexdigest()
        response = await self._send_with_retry(
            "PUT",
            url,
            operation=f"S3 UploadPart {part_number} '{norm_key}'",
            extra_headers={"Content-Length": str(len(part_bytes))},
            payload_sha256=part_sha,
            content_factory=lambda data=part_bytes: data,
        )
        if response.status_code not in (200, 201):
            raise StorageError(
                f"S3 UploadPart {part_number} '{norm_key}' returned HTTP {response.status_code}: {response.text[:300]}"
            )
        etag_raw = response.headers.get("etag", "").strip()
        if not etag_raw:
            raise StorageError(f"S3 UploadPart {part_number} '{norm_key}' response missing ETag.")
        return etag_raw.strip('"')

    async def _complete_multipart_upload(
        self,
        norm_key: str,
        *,
        upload_id: str,
        parts: list[tuple[int, str]],
    ) -> str | None:
        encoded_uid = quote(upload_id, safe="-_.~")
        url = self._build_url(norm_key, query=f"uploadId={encoded_uid}")
        xml_parts = [
            '<CompleteMultipartUpload xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
            *(f'<Part><PartNumber>{num}</PartNumber><ETag>"{xml_escape(etag)}"</ETag></Part>' for num, etag in parts),
            "</CompleteMultipartUpload>",
        ]
        xml_body = "".join(xml_parts).encode("utf-8")
        body_sha = hashlib.sha256(xml_body).hexdigest()
        response = await self._send_with_retry(
            "POST",
            url,
            operation=f"S3 CompleteMultipartUpload '{norm_key}'",
            extra_headers={"Content-Type": "application/xml", "Content-Length": str(len(xml_body))},
            payload_sha256=body_sha,
            content_factory=lambda data=xml_body: data,
        )
        if response.status_code not in (200, 201):
            raise StorageError(
                f"S3 CompleteMultipartUpload '{norm_key}' returned HTTP {response.status_code}: {response.text[:300]}"
            )
        root_tag, fields = _parse_s3_xml_fields(response.content)
        if root_tag == "Error" or "Code" in fields:
            raise StorageError(
                f"S3 CompleteMultipartUpload '{norm_key}' error: {fields.get('Code', 'Unknown')}: "
                f"{fields.get('Message', '')}"
            )
        etag_raw = fields.get("ETag") or response.headers.get("etag")
        return etag_raw.strip('"') if etag_raw else None

    async def _abort_multipart_upload(self, norm_key: str, *, upload_id: str) -> None:
        encoded_uid = quote(upload_id, safe="-_.~")
        url = self._build_url(norm_key, query=f"uploadId={encoded_uid}")
        headers = sign_s3_request("DELETE", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
        client = self._get_client()
        try:
            await asyncio.wait_for(client.delete(url, headers=headers), timeout=min(self._config.timeout_seconds, 5.0))
        except Exception:
            return None

    async def _put_file_multipart(
        self,
        norm_key: str,
        source_path: Path,
        *,
        file_size: int,
        content_type: str,
        expected_sha256: str | None,
    ) -> StoredObjectMeta:
        part_size = max(
            self._config.multipart_part_size_bytes,
            math.ceil(file_size / _S3_MAX_MULTIPART_PARTS),
        )
        upload_id = await self._initiate_multipart_upload(norm_key, content_type=content_type)
        parts: list[tuple[int, str]] = []
        whole_digest = hashlib.sha256() if expected_sha256 is not None else None
        uploaded_bytes = 0
        try:
            fh = await asyncio.to_thread(_open_rb, source_path)
            try:
                part_number = 1
                while True:
                    part_bytes = await asyncio.to_thread(_read_exact_part, fh, part_size)
                    if not part_bytes:
                        break
                    if whole_digest is not None:
                        whole_digest.update(part_bytes)
                    etag = await self._upload_multipart_part(
                        norm_key,
                        upload_id=upload_id,
                        part_number=part_number,
                        part_bytes=part_bytes,
                    )
                    parts.append((part_number, etag))
                    uploaded_bytes += len(part_bytes)
                    part_number += 1
            finally:
                await asyncio.to_thread(fh.close)

            if expected_sha256 is not None and whole_digest is not None and whole_digest.hexdigest() != expected_sha256:
                raise StorageError(f"Source file changed during multipart upload for '{norm_key}'.")
            if not parts:
                raise StorageError(f"Multipart upload for '{norm_key}' read zero bytes.")
            final_etag = await self._complete_multipart_upload(norm_key, upload_id=upload_id, parts=parts)
        except BaseException:
            await self._abort_multipart_upload(norm_key, upload_id=upload_id)
            raise

        return StoredObjectMeta(
            key=norm_key,
            size_bytes=uploaded_bytes,
            last_modified=datetime.now(UTC),
            etag=final_etag,
            content_type=content_type,
        )

    async def _put_bytes_multipart(
        self,
        norm_key: str,
        data: bytes,
        *,
        content_type: str,
    ) -> StoredObjectMeta:
        part_size = max(
            self._config.multipart_part_size_bytes,
            math.ceil(len(data) / _S3_MAX_MULTIPART_PARTS),
        )
        upload_id = await self._initiate_multipart_upload(norm_key, content_type=content_type)
        parts: list[tuple[int, str]] = []
        try:
            for idx, offset in enumerate(range(0, len(data), part_size), start=1):
                part_bytes = data[offset : offset + part_size]
                etag = await self._upload_multipart_part(
                    norm_key,
                    upload_id=upload_id,
                    part_number=idx,
                    part_bytes=part_bytes,
                )
                parts.append((idx, etag))
            final_etag = await self._complete_multipart_upload(norm_key, upload_id=upload_id, parts=parts)
        except BaseException:
            await self._abort_multipart_upload(norm_key, upload_id=upload_id)
            raise
        return StoredObjectMeta(
            key=norm_key,
            size_bytes=len(data),
            last_modified=datetime.now(UTC),
            etag=final_etag,
            content_type=content_type,
        )

    async def put_object_file(
        self,
        key: str,
        source_path: Path,
        *,
        content_type: str = "application/octet-stream",
        content_sha256: str | None = None,
    ) -> StoredObjectMeta:
        norm_key = validate_object_key(key)
        file_size = await asyncio.to_thread(_stat_source_file, source_path)
        expected_sha: str | None = None
        if content_sha256 is not None:
            expected_sha = content_sha256.strip().lower()
            if not _SHA256_HEX_RE.fullmatch(expected_sha):
                raise StorageError("content_sha256 must be a 64-character SHA-256 hex digest.")

        if file_size > self._config.multipart_threshold_bytes:
            return await self._put_file_multipart(
                norm_key,
                source_path,
                file_size=file_size,
                content_type=content_type,
                expected_sha256=expected_sha,
            )

        payload_sha = (
            expected_sha if expected_sha is not None else await asyncio.to_thread(_hash_file_sha256, source_path)
        )
        url = self._build_url(norm_key)
        response = await self._send_with_retry(
            "PUT",
            url,
            operation=f"S3 PUT '{norm_key}'",
            extra_headers={"Content-Type": content_type, "Content-Length": str(file_size)},
            payload_sha256=payload_sha,
            content_factory=lambda p=source_path: _iter_file_chunks(p),
        )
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
        if len(data) > self._config.multipart_threshold_bytes:
            return await self._put_bytes_multipart(norm_key, data, content_type=content_type)

        payload_sha = hashlib.sha256(data).hexdigest()
        url = self._build_url(norm_key)
        response = await self._send_with_retry(
            "PUT",
            url,
            operation=f"S3 PUT '{norm_key}'",
            extra_headers={"Content-Type": content_type, "Content-Length": str(len(data))},
            payload_sha256=payload_sha,
            content_factory=lambda payload=data: payload,
        )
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
        client = self._get_client()
        max_retries = self._config.max_retries

        for attempt in range(max_retries + 1):
            headers = sign_s3_request("GET", url, credentials=self._credentials, payload_sha256=EMPTY_PAYLOAD_SHA256)
            yielded = False
            should_retry = False
            try:
                async with client.stream("GET", url, headers=headers) as response:
                    if response.status_code == 404:
                        raise ObjectNotFoundError(f"S3 object not found: '{norm_key}'")
                    if response.status_code in _TRANSIENT_STATUS_CODES and attempt < max_retries:
                        await response.aread()
                        should_retry = True
                    elif response.status_code >= 400:
                        body = (await response.aread()).decode("utf-8", errors="replace")[:300]
                        raise StorageError(f"S3 GET '{norm_key}' returned HTTP {response.status_code}: {body}")
                    else:
                        async for chunk in response.aiter_bytes(chunk_size=chunk_size):
                            yielded = True
                            yield chunk
                        return
            except (ObjectNotFoundError, StorageError):
                raise
            except httpx.TransportError as exc:
                if not yielded and attempt < max_retries:
                    should_retry = True
                else:
                    raise StorageError(f"S3 GET stream failed for '{norm_key}': {exc}") from exc
            except httpx.HTTPError as exc:
                raise StorageError(f"S3 GET stream failed for '{norm_key}': {exc}") from exc

            if should_retry:
                await asyncio.sleep(self._retry_delay(attempt))

    async def get_object_to_file(self, key: str, dest_path: Path, *, chunk_size: int = 65536) -> StoredObjectMeta:
        norm_key = validate_object_key(key)

        def _open_temp() -> tuple[Path, Any]:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, prefix=".s3-dl-")
            return Path(tmp_name), os.fdopen(fd, "wb")

        def _finalize(file_obj: Any, tmp: Path) -> None:
            file_obj.close()
            os.replace(tmp, dest_path)

        tmp_path, fh = await asyncio.to_thread(_open_temp)
        total = 0
        try:
            async for chunk in self.get_object_stream(norm_key, chunk_size=chunk_size):
                await asyncio.to_thread(fh.write, chunk)
                total += len(chunk)
            await asyncio.to_thread(_finalize, fh, tmp_path)
        except BaseException:
            try:
                fh.close()
            finally:
                tmp_path.unlink(missing_ok=True)
            raise
        return StoredObjectMeta(key=norm_key, size_bytes=total, last_modified=datetime.now(UTC))

    async def head_object(self, key: str) -> StoredObjectMeta | None:
        norm_key = validate_object_key(key)
        url = self._build_url(norm_key)
        response = await self._send_with_retry(
            "HEAD",
            url,
            operation=f"S3 HEAD '{norm_key}'",
            payload_sha256=EMPTY_PAYLOAD_SHA256,
        )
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
        response = await self._send_with_retry(
            "DELETE",
            url,
            operation=f"S3 DELETE '{norm_key}'",
            payload_sha256=EMPTY_PAYLOAD_SHA256,
        )
        if response.status_code == 404:
            return False
        if response.status_code in (200, 204):
            return True
        raise StorageError(f"S3 DELETE '{norm_key}' returned HTTP {response.status_code}: {response.text[:300]}")

    async def list_objects(self, prefix: str = "") -> list[StoredObjectMeta]:
        clean_prefix = validate_prefix(prefix)
        results: list[StoredObjectMeta] = []
        continuation_token: str | None = None
        seen_tokens: set[str] = set()
        pages = 0

        while True:
            pages += 1
            if pages > self._config.max_list_pages:
                raise StorageError(
                    f"S3 ListObjectsV2 exceeded maximum page limit ({self._config.max_list_pages}) "
                    f"for prefix '{clean_prefix}'."
                )
            q_parts = ["list-type=2"]
            if clean_prefix:
                q_parts.append(f"prefix={quote(clean_prefix, safe='-_.~')}")
            if continuation_token:
                q_parts.append(f"continuation-token={quote(continuation_token, safe='-_.~')}")
            url = self._build_url(None, query="&".join(q_parts))
            response = await self._send_with_retry(
                "GET",
                url,
                operation=f"S3 ListObjectsV2 prefix '{clean_prefix}'",
                payload_sha256=EMPTY_PAYLOAD_SHA256,
            )
            if response.status_code >= 400:
                raise StorageError(f"S3 ListObjectsV2 returned HTTP {response.status_code}: {response.text[:300]}")
            page_items, is_truncated, next_token = _parse_list_objects_v2_xml(response.content)
            results.extend(page_items)
            if len(results) > self._config.max_list_objects:
                raise StorageError(
                    f"S3 ListObjectsV2 exceeded maximum object limit ({self._config.max_list_objects}) "
                    f"for prefix '{clean_prefix}'."
                )
            if not is_truncated or not next_token:
                break
            if next_token in seen_tokens:
                raise StorageError(
                    f"S3 ListObjectsV2 returned repeated continuation token for prefix '{clean_prefix}'."
                )
            seen_tokens.add(next_token)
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
        if self._config.skip_bucket_ensure:
            return
        url = self._build_url(None)
        head_resp = await self._send_with_retry(
            "HEAD",
            url,
            operation=f"S3 HEAD bucket '{self._config.bucket}'",
            payload_sha256=EMPTY_PAYLOAD_SHA256,
        )
        if head_resp.status_code == 200:
            return
        if head_resp.status_code == 403 and not self._config.auto_create_bucket:
            return
        if head_resp.status_code not in (404, 400):
            raise StorageError(f"S3 HEAD bucket '{self._config.bucket}' returned HTTP {head_resp.status_code}")
        if not self._config.auto_create_bucket:
            raise StorageError(
                f"S3 bucket '{self._config.bucket}' not found (HTTP {head_resp.status_code}) "
                "and S3_AUTO_CREATE_BUCKET is disabled."
            )

        region = self._config.region.strip()
        if region != "us-east-1":
            body = (
                '<CreateBucketConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<LocationConstraint>{xml_escape(region)}</LocationConstraint>"
                "</CreateBucketConfiguration>"
            ).encode()
            payload_sha = hashlib.sha256(body).hexdigest()
            put_extra: dict[str, str] | None = {
                "Content-Type": "application/xml",
                "Content-Length": str(len(body)),
            }

            def _bucket_body() -> bytes:
                return body

            content_factory: Callable[[], bytes] | None = _bucket_body
        else:
            payload_sha = EMPTY_PAYLOAD_SHA256
            put_extra = None
            content_factory = None

        put_resp = await self._send_with_retry(
            "PUT",
            url,
            operation=f"S3 PUT bucket '{self._config.bucket}'",
            extra_headers=put_extra,
            payload_sha256=payload_sha,
            content_factory=content_factory,
        )
        if put_resp.status_code in (200, 204):
            return
        if put_resp.status_code == 409:
            err_code = _parse_s3_error_code(put_resp.content)
            if err_code in (None, "BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                return
        raise StorageError(
            f"S3 PUT bucket '{self._config.bucket}' returned HTTP {put_resp.status_code}: {put_resp.text[:300]}"
        )

    async def sync_prefix_to_dir(self, prefix: str, target_dir: Path) -> int:
        clean_prefix = validate_prefix(prefix)
        list_prefix = clean_prefix if (not clean_prefix or clean_prefix.endswith("/")) else f"{clean_prefix}/"
        target_root = target_dir.resolve()
        await asyncio.to_thread(target_root.mkdir, parents=True, exist_ok=True)
        objects = await self.list_objects(list_prefix)
        downloaded = 0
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


__all__ = [
    "DEFAULT_S3_MAX_LIST_OBJECTS",
    "DEFAULT_S3_MAX_LIST_PAGES",
    "DEFAULT_S3_MAX_RETRIES",
    "DEFAULT_S3_MULTIPART_PART_SIZE_BYTES",
    "DEFAULT_S3_MULTIPART_THRESHOLD_BYTES",
    "DEFAULT_S3_TIMEOUT_SECONDS",
    "S3Config",
    "S3SnapshotStore",
]
