"""Tests for INV-STORAGE-S3-SIGV4-AND-PRESIGN: AWS SigV4 signing, presigning, S3SnapshotStore, and FilesystemSnapshotStore."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlsplit
from xml.sax.saxutils import escape as xml_escape

import httpx
import pytest

from factory_core.storage import (
    EMPTY_PAYLOAD_SHA256,
    FilesystemSnapshotStore,
    ObjectNotFoundError,
    S3Config,
    S3SnapshotStore,
    SigV4Credentials,
    StorageError,
    create_snapshot_store_from_env,
    presign_s3_get_url,
    repo_object_segment,
    sign_s3_request,
    snapshot_object_key,
    validate_object_key,
)


class _MockS3Server:
    """Minimal in-memory path-style S3/RustFS HTTP responder that independently verifies AWS SigV4 signatures."""

    def __init__(
        self,
        *,
        page_size: int = 2,
        access_key_id: str = "rustfsadmin",
        secret_access_key: str = "rustfssecret",
        region: str = "us-east-1",
    ) -> None:
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], tuple[bytes, str, datetime]] = {}
        self.seen_requests: list[httpx.Request] = []
        self.page_size = page_size
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.region = region
        self.inject_xml_payload: bytes | None = None

    def _verify_sigv4(self, request: httpx.Request) -> None:
        """Independently verify AWS S3 SigV4 header signature against raw request URI (catches double-encoding)."""
        auth = request.headers.get("authorization", "")
        assert auth.startswith("AWS4-HMAC-SHA256 "), f"Missing SigV4 header: {auth!r}"
        parts_map: dict[str, str] = {}
        for part in auth[len("AWS4-HMAC-SHA256 ") :].split(","):
            k, v = part.strip().split("=", 1)
            parts_map[k] = v
        cred_parts = parts_map["Credential"].split("/")
        assert cred_parts[0] == self.access_key_id
        date_stamp, region, service, terminator = cred_parts[1], cred_parts[2], cred_parts[3], cred_parts[4]
        assert region == self.region and service == "s3" and terminator == "aws4_request"

        signed_headers = parts_map["SignedHeaders"].split(";")
        amz_date = request.headers["x-amz-date"]
        payload_hash = request.headers["x-amz-content-sha256"]
        parsed = urlsplit(str(request.url))
        # Raw wire path MUST be single-encoded (never %252B / %2520 / %2528).
        canonical_uri = parsed.path or "/"
        qs_pairs = sorted(
            (quote(k, safe="-_.~"), quote(v, safe="-_.~")) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        )
        canonical_qs = "&".join(f"{k}={v}" for k, v in qs_pairs)
        canonical_headers = "".join(f"{h}:{' '.join(request.headers[h].strip().split())}\n" for h in signed_headers)
        canonical_request = "\n".join(
            [
                request.method.upper(),
                canonical_uri,
                canonical_qs,
                canonical_headers,
                ";".join(signed_headers),
                payload_hash,
            ]
        )
        scope = f"{date_stamp}/{region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        k_date = hmac.new(f"AWS4{self.secret_access_key}".encode(), date_stamp.encode(), hashlib.sha256).digest()
        k_region = hmac.new(k_date, region.encode(), hashlib.sha256).digest()
        k_service = hmac.new(k_region, b"s3", hashlib.sha256).digest()
        k_signing = hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()
        expected_sig = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        assert hmac.compare_digest(parts_map["Signature"], expected_sig), (
            f"SigV4 SignatureDoesNotMatch for {request.method} {request.url}"
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen_requests.append(request)
        self._verify_sigv4(request)

        parsed = urlsplit(str(request.url))
        parts = [unquote(p) for p in parsed.path.lstrip("/").split("/") if p]
        if not parts:
            return httpx.Response(400, text="missing bucket")
        bucket = parts[0]
        key = "/".join(parts[1:]) if len(parts) > 1 else ""

        if not key:
            if request.method == "HEAD":
                return httpx.Response(200 if bucket in self.buckets else 404)
            if request.method == "PUT":
                self.buckets.add(bucket)
                return httpx.Response(200)
            if request.method == "GET":
                if self.inject_xml_payload is not None:
                    return httpx.Response(200, content=self.inject_xml_payload)
                qs = parse_qs(parsed.query)
                prefix = qs.get("prefix", [""])[0]
                token = qs.get("continuation-token", [None])[0]
                start = int(token) if token else 0
                matched = sorted(
                    ((k, v) for (b, k), v in self.objects.items() if b == bucket and k.startswith(prefix)),
                    key=lambda item: item[0],
                )
                page = matched[start : start + self.page_size]
                truncated = (start + self.page_size) < len(matched)
                next_tok = str(start + self.page_size) if truncated else ""
                chunks = [
                    '<?xml version="1.0" encoding="UTF-8"?>',
                    '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
                    f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>",
                ]
                if next_tok:
                    chunks.append(f"<NextContinuationToken>{next_tok}</NextContinuationToken>")
                for obj_key, (data, _ct, ts) in page:
                    etag = hashlib.md5(data, usedforsecurity=False).hexdigest()
                    chunks.append(
                        "<Contents>"
                        f"<Key>{xml_escape(obj_key)}</Key>"
                        f"<LastModified>{ts.strftime('%Y-%m-%dT%H:%M:%SZ')}</LastModified>"
                        f"<ETag>&quot;{etag}&quot;</ETag>"
                        f"<Size>{len(data)}</Size>"
                        "</Contents>"
                    )
                chunks.append("</ListBucketResult>")
                return httpx.Response(200, content="".join(chunks).encode("utf-8"))
            return httpx.Response(405)

        if request.method == "PUT":
            body = request.read()
            expected_sha = request.headers.get("x-amz-content-sha256", "")
            assert expected_sha == hashlib.sha256(body).hexdigest()
            ct = request.headers.get("content-type", "application/octet-stream")
            self.objects[(bucket, key)] = (body, ct, datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC))
            etag = hashlib.md5(body, usedforsecurity=False).hexdigest()
            return httpx.Response(200, headers={"ETag": f'"{etag}"'})

        if request.method == "HEAD":
            item = self.objects.get((bucket, key))
            if item is None:
                return httpx.Response(404)
            data, ct, _ts = item
            etag = hashlib.md5(data, usedforsecurity=False).hexdigest()
            return httpx.Response(
                200,
                headers={
                    "Content-Length": str(len(data)),
                    "Content-Type": ct,
                    "ETag": f'"{etag}"',
                    "Last-Modified": "Wed, 30 Dec 2026 10:00:00 GMT",
                },
            )

        if request.method == "GET":
            item = self.objects.get((bucket, key))
            if item is None:
                return httpx.Response(404)
            data, ct, _ts = item
            return httpx.Response(200, content=data, headers={"Content-Type": ct, "Content-Length": str(len(data))})

        if request.method == "DELETE":
            if (bucket, key) not in self.objects:
                return httpx.Response(404)
            del self.objects[(bucket, key)]
            return httpx.Response(204)

        return httpx.Response(405)


@pytest.mark.invariant
def test_s3_sigv4_signing_presign_and_store_roundtrip(tmp_path: Path) -> None:
    """Verify INV-STORAGE-S3-SIGV4-AND-PRESIGN across SigV4 signing, presigned URLs, S3SnapshotStore, and FilesystemSnapshotStore."""
    # 1. Object key validation, self-describing repo_object_segment & immutable content-addressed snapshot key builder
    assert repo_object_segment(repo_id=42) == "repo-42"
    assert repo_object_segment(repo_id=42, repo_slug="Acme/Payments") == "acme__payments--42"
    assert repo_object_segment(repo_id=7, repo_slug="org/sub-group/my-repo") == "org__sub-group__my-repo--7"
    long_seg = repo_object_segment(repo_id=9, repo_slug=f"org/{'a' * 120}/{'b' * 120}")
    assert long_seg.endswith("--9") and len(long_seg) <= 135
    for bad_slug in ("", "single", "acme/foo.git", "../evil", "acme/bad..name", "acme/bad space", "acme\\repo"):
        with pytest.raises(StorageError):
            repo_object_segment(repo_id=1, repo_slug=bad_slug)

    sha = "a" * 40
    digest = "0123456789abcdef" * 4
    zst_key = snapshot_object_key(
        repo_id=42,
        commit_sha=sha,
        schema_version="v3",
        embedding_schema_version="harrier-v1",
        uncompressed_sha256=digest,
        encoding="zstd",
    )
    assert zst_key == f"snapshots/repo-42/{sha}/v3_harrier-v1/{digest[:16]}/index.db.zst"
    slug_zst_key = snapshot_object_key(
        repo_id=42,
        repo_slug="acme/payments",
        commit_sha=sha,
        schema_version="v3",
        embedding_schema_version="harrier-v1",
        uncompressed_sha256=digest,
        encoding="zstd",
    )
    assert slug_zst_key == f"snapshots/acme__payments--42/{sha}/v3_harrier-v1/{digest[:16]}/index.db.zst"
    gz_key = snapshot_object_key(
        repo_id=42,
        commit_sha=sha,
        schema_version="v3",
        embedding_schema_version="",
        uncompressed_sha256=digest,
        encoding="gzip",
    )
    assert gz_key == f"snapshots/repo-42/{sha}/v3_none/{digest[:16]}/index.db.gz"

    for bad_key in ("", "  ", "/leading", "trailing/", "a//b", "../escape", "a/../b", "a\\b", "bad\x00key"):
        with pytest.raises(StorageError):
            validate_object_key(bad_key)

    with pytest.raises(StorageError):
        snapshot_object_key(
            repo_id=0,
            commit_sha=sha,
            schema_version="v3",
            embedding_schema_version="",
            uncompressed_sha256=digest,
            encoding="zstd",
        )
    with pytest.raises(StorageError):
        snapshot_object_key(
            repo_id=1,
            commit_sha="not-hex",
            schema_version="v3",
            embedding_schema_version="",
            uncompressed_sha256=digest,
            encoding="zstd",
        )

    # 2. AWS SigV4 signing & canonical Host default port omission (:80 / :443 omitted; :9000 preserved)
    creds = SigV4Credentials(
        access_key_id="AKIAEXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        session_token="temp-session-tok",
    )
    fixed_time = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    hdrs_https_default = sign_s3_request(
        "GET",
        "https://s3.example.com:443/eidos-factory/test.zst",
        credentials=creds,
        payload_sha256=EMPTY_PAYLOAD_SHA256,
        now=fixed_time,
    )
    assert hdrs_https_default["Host"] == "s3.example.com"
    assert hdrs_https_default["x-amz-date"] == "20261230T120000Z"
    assert hdrs_https_default["x-amz-security-token"] == "temp-session-tok"
    assert hdrs_https_default["Authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20261230/us-east-1/s3/aws4_request"
    )

    hdrs_rustfs = sign_s3_request(
        "PUT",
        "http://rustfs:9000/eidos-factory/test.zst",
        credentials=creds,
        payload_sha256=hashlib.sha256(b"hello").hexdigest(),
        now=fixed_time,
    )
    assert hdrs_rustfs["Host"] == "rustfs:9000"
    assert hdrs_rustfs["x-amz-content-sha256"] == hashlib.sha256(b"hello").hexdigest()

    # Presigned GET URL canonicalizes default :443 port and embeds SigV4 query parameters
    presigned = presign_s3_get_url(
        "https://cdn.example.com:443/eidos-factory/snapshots/repo-1/index.db.zst",
        credentials=creds,
        expires_seconds=300,
        extra_query_params={"response-content-disposition": 'attachment; filename="index.db.zst"'},
        now=fixed_time,
    )
    parsed_pre = urlsplit(presigned)
    assert parsed_pre.netloc == "cdn.example.com"
    qs = parse_qs(parsed_pre.query)
    assert qs["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert qs["X-Amz-Expires"] == ["300"]
    assert qs["X-Amz-SignedHeaders"] == ["host"]
    assert len(qs["X-Amz-Signature"][0]) == 64

    with pytest.raises(ValueError, match="expires_seconds"):
        presign_s3_get_url("https://s3.example.com/b/k", credentials=creds, expires_seconds=0)

    # 3. Full S3SnapshotStore roundtrip via MockTransport (including streaming PUT, pagination, presign public URL, sync)
    mock_s3 = _MockS3Server(page_size=2)

    async def _exercise_s3() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock_s3.handler)) as client:
            store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    public_endpoint_url="https://public-s3.example.com:443",
                    bucket="eidos-factory",
                    access_key_id="rustfsadmin",
                    secret_access_key="rustfssecret",
                    region="us-east-1",
                    force_path_style=True,
                ),
                http_client=client,
            )
            assert await store.check_health() is False
            await store.ensure_bucket()
            assert await store.check_health() is True
            # Idempotent second ensure_bucket
            await store.ensure_bucket()

            src_file = tmp_path / "snapshot.zst"
            payload = b"compressed-sqlite-bytes-" * 100
            src_file.write_bytes(payload)
            wire_sha = hashlib.sha256(payload).hexdigest()

            meta = await store.put_object_file(zst_key, src_file, content_sha256=wire_sha)
            assert meta.key == zst_key and meta.size_bytes == len(payload)

            # Auto-computed sha256 upload + bytes upload
            await store.put_object_file("models/harrier/weights.onnx", src_file)
            await store.put_object_bytes("models/harrier/tokenizer.json", b'{"vocab":1}')
            await store.put_object_bytes("models/harrier/config.json", b'{"dim":384}')

            # HEAD + streaming GET + atomic GET to file
            head = await store.head_object(zst_key)
            assert head is not None and head.size_bytes == len(payload) and head.last_modified is not None
            assert await store.head_object("snapshots/missing.zst") is None

            chunks: list[bytes] = []
            async for chunk in store.get_object_stream(zst_key, chunk_size=128):
                chunks.append(chunk)
            assert b"".join(chunks) == payload

            out_file = tmp_path / "downloaded" / "index.db.zst"
            dl_meta = await store.get_object_to_file(zst_key, out_file)
            assert dl_meta.size_bytes == len(payload)
            assert out_file.read_bytes() == payload

            with pytest.raises(ObjectNotFoundError):
                async for _ in store.get_object_stream("snapshots/does-not-exist.zst"):
                    pass

            # Presigned GET uses public_endpoint_url (with default :443 stripped)
            pub_url = store.presign_get_url(zst_key, expires_seconds=120, response_content_type="application/zstd")
            assert pub_url.startswith("https://public-s3.example.com/eidos-factory/")
            assert "X-Amz-Signature=" in pub_url

            # Paginated ListObjectsV2 (3 objects with page_size=2 exercises NextContinuationToken)
            listed = await store.list_objects("models/harrier/")
            assert [obj.key for obj in listed] == [
                "models/harrier/config.json",
                "models/harrier/tokenizer.json",
                "models/harrier/weights.onnx",
            ]
            assert all(obj.last_modified is not None for obj in listed)

            # sync_prefix_to_dir downloads all 3 files once, skips already-synced files on second call
            model_dir = tmp_path / "models_sync"
            count_1 = await store.sync_prefix_to_dir("models/harrier/", model_dir)
            assert count_1 == 3
            assert (model_dir / "tokenizer.json").read_bytes() == b'{"vocab":1}'
            count_2 = await store.sync_prefix_to_dir("models/harrier/", model_dir)
            assert count_2 == 0

            # XML entity / XXE injection rejected safely
            mock_s3.inject_xml_payload = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bad">]><ListBucketResult/>'
            with pytest.raises(StorageError, match="Forbidden XML"):
                await store.list_objects("models/")
            mock_s3.inject_xml_payload = None

            # Special-character key (+, space, parentheses) must single-encode and verify cleanly under AWS SigV4!
            special_key = "models/harrier/foo+bar (1).onnx"
            special_payload = b"special-onnx-bytes"
            await store.put_object_bytes(special_key, special_payload)
            special_head = await store.head_object(special_key)
            assert special_head is not None and special_head.size_bytes == len(special_payload)
            special_chunks: list[bytes] = []
            async for chunk in store.get_object_stream(special_key):
                special_chunks.append(chunk)
            assert b"".join(special_chunks) == special_payload

            special_presigned = store.presign_get_url(special_key, expires_seconds=120)
            parsed_sp = urlsplit(special_presigned)
            assert parsed_sp.path == "/eidos-factory/models/harrier/foo%2Bbar%20%281%29.onnx"
            assert (
                "%252B" not in special_presigned
                and "%2520" not in special_presigned
                and "%2528" not in special_presigned
            )
            # Independently verify presigned URL X-Amz-Signature matches single-encoded canonical URI
            sp_params = parse_qsl(parsed_sp.query, keep_blank_values=True)
            sp_sig = dict(sp_params)["X-Amz-Signature"]
            sp_signed_pairs = sorted(
                (quote(k, safe="-_.~"), quote(v, safe="-_.~")) for k, v in sp_params if k != "X-Amz-Signature"
            )
            sp_amz_date = dict(sp_params)["X-Amz-Date"]
            sp_date_stamp = sp_amz_date[:8]
            sp_scope = f"{sp_date_stamp}/us-east-1/s3/aws4_request"
            sp_canon = "\n".join(
                [
                    "GET",
                    parsed_sp.path,
                    "&".join(f"{k}={v}" for k, v in sp_signed_pairs),
                    f"host:{parsed_sp.netloc}\n",
                    "host",
                    "UNSIGNED-PAYLOAD",
                ]
            )
            sp_sts = "\n".join(
                [
                    "AWS4-HMAC-SHA256",
                    sp_amz_date,
                    sp_scope,
                    hashlib.sha256(sp_canon.encode("utf-8")).hexdigest(),
                ]
            )
            k_d = hmac.new(b"AWS4rustfssecret", sp_date_stamp.encode(), hashlib.sha256).digest()
            k_r = hmac.new(k_d, b"us-east-1", hashlib.sha256).digest()
            k_s = hmac.new(k_r, b"s3", hashlib.sha256).digest()
            k_sig = hmac.new(k_s, b"aws4_request", hashlib.sha256).digest()
            expected_sp_sig = hmac.new(k_sig, sp_sts.encode("utf-8"), hashlib.sha256).hexdigest()
            assert hmac.compare_digest(sp_sig, expected_sp_sig)
            assert await store.delete_object(special_key) is True

            # Delete existing and absent object
            assert await store.delete_object(zst_key) is True
            assert await store.delete_object(zst_key) is False
            await store.aclose()

    asyncio.run(_exercise_s3())

    # 4. FilesystemSnapshotStore parity roundtrip
    async def _exercise_fs() -> None:
        fs_store = FilesystemSnapshotStore(tmp_path / "fs-store")
        await fs_store.ensure_bucket()
        assert await fs_store.check_health() is True

        src = tmp_path / "local.zst"
        src.write_bytes(b"fs-payload-data")
        m1 = await fs_store.put_object_file(zst_key, src)
        assert m1.size_bytes == len(b"fs-payload-data")
        await fs_store.put_object_bytes("models/m/a.bin", b"aaa")
        await fs_store.put_object_bytes("models/m/b.bin", b"bbbb")

        assert fs_store.presign_get_url(zst_key) is None
        head = await fs_store.head_object(zst_key)
        assert head is not None and head.size_bytes == len(b"fs-payload-data")
        assert await fs_store.head_object("snapshots/nope.zst") is None

        collected = bytearray()
        async for chunk in fs_store.get_object_stream(zst_key, chunk_size=4):
            collected.extend(chunk)
        assert bytes(collected) == b"fs-payload-data"

        dest = tmp_path / "fs-out" / "restored.zst"
        await fs_store.get_object_to_file(zst_key, dest)
        assert dest.read_bytes() == b"fs-payload-data"

        sync_dir = tmp_path / "fs-sync"
        assert await fs_store.sync_prefix_to_dir("models/m/", sync_dir) == 2
        assert await fs_store.sync_prefix_to_dir("models/m/", sync_dir) == 0
        assert (sync_dir / "a.bin").read_bytes() == b"aaa"

        listed = await fs_store.list_objects("models/m/")
        assert [o.key for o in listed] == ["models/m/a.bin", "models/m/b.bin"]

        assert await fs_store.delete_object(zst_key) is True
        assert await fs_store.delete_object(zst_key) is False
        with pytest.raises(ObjectNotFoundError):
            await fs_store.get_object_to_file(zst_key, dest)
        await fs_store.aclose()

    asyncio.run(_exercise_fs())

    # 5. Factory helper create_snapshot_store_from_env
    fs_from_env = create_snapshot_store_from_env(
        {"STORAGE_BACKEND": "filesystem", "SNAPSHOT_LOCAL_DIR": str(tmp_path / "env-fs")}
    )
    assert isinstance(fs_from_env, FilesystemSnapshotStore)

    s3_from_env = create_snapshot_store_from_env(
        {
            "STORAGE_BACKEND": "s3",
            "S3_ENDPOINT_URL": "http://rustfs:9000",
            "S3_BUCKET": "eidos-factory",
            "S3_ACCESS_KEY_ID": "ak",
            "S3_SECRET_ACCESS_KEY": "sk",
            "S3_FORCE_PATH_STYLE": "true",
        }
    )
    assert isinstance(s3_from_env, S3SnapshotStore)
    assert s3_from_env.config.force_path_style is True

    with pytest.raises(StorageError, match="Missing required S3"):
        create_snapshot_store_from_env({"STORAGE_BACKEND": "s3"})
    with pytest.raises(StorageError, match="Unsupported STORAGE_BACKEND"):
        create_snapshot_store_from_env({"STORAGE_BACKEND": "gcs-native"})

    # 6. Additional S3 edge-case coverage: virtual-hosted URL, config validation, HTTP 500 & transport error handling
    vh_store = S3SnapshotStore(
        S3Config(
            endpoint_url="https://s3.us-east-1.amazonaws.com",
            bucket="my-bucket",
            access_key_id="ak",
            secret_access_key="sk",
            force_path_style=False,
        )
    )
    assert vh_store.presign_get_url("snapshots/a.zst").startswith(
        "https://my-bucket.s3.us-east-1.amazonaws.com/snapshots/a.zst?"
    )
    for ep, bkt, ak, sk, reg in (
        ("ftp://bad", "valid-bucket", "a", "s", "us-east-1"),
        ("http://rustfs:9000", "BAD_BUCKET", "a", "s", "us-east-1"),
        ("http://rustfs:9000", "valid-bucket", "", "s", "us-east-1"),
        ("http://rustfs:9000", "valid-bucket", "a", "s", ""),
    ):
        with pytest.raises(StorageError):
            S3Config(endpoint_url=ep, bucket=bkt, access_key_id=ak, secret_access_key=sk, region=reg)

    async def _exercise_s3_errors() -> None:
        def _err_handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="internal failure")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_err_handler)) as err_client:
            err_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="eidos-factory",
                    access_key_id="ak",
                    secret_access_key="sk",
                ),
                http_client=err_client,
            )
            assert await err_store.check_health() is False
            with pytest.raises(StorageError, match="500"):
                await err_store.put_object_bytes("a/b.bin", b"hi")
            with pytest.raises(StorageError, match="500"):
                await err_store.head_object("a/b.bin")
            with pytest.raises(StorageError, match="500"):
                await err_store.delete_object("a/b.bin")
            with pytest.raises(StorageError, match="500"):
                await err_store.list_objects("a/")
            with pytest.raises(StorageError, match="500"):
                await err_store.ensure_bucket()
            with pytest.raises(StorageError, match="500"):
                async for _ in err_store.get_object_stream("a/b.bin"):
                    pass
            with pytest.raises(StorageError, match="not found"):
                await err_store.put_object_file("a/b.bin", tmp_path / "does-not-exist.bin")

    asyncio.run(_exercise_s3_errors())


def test_portal_prefix_key_and_asset_path_validation() -> None:
    """Verify M10: backwards-compatible and immutable build_id portal prefixes, keys, and strict validators."""
    from factory_core.storage import (
        is_immutable_portal_asset,
        portal_object_key,
        portal_object_prefix,
        validate_portal_asset_path,
        validate_portal_prefix,
        validate_prefix,
    )

    sha = "A" * 40
    sha_l = "a" * 40
    assert portal_object_prefix(repo_id=5, commit_sha=sha) == f"portals/repo-5/{sha_l}"
    assert (
        portal_object_prefix(repo_id=5, commit_sha=sha, repo_slug="acme/payments")
        == f"portals/acme__payments--5/{sha_l}"
    )
    assert (
        portal_object_prefix(repo_id=5, commit_sha=sha, build_id="DeadBeef01234567")
        == f"portals/repo-5/{sha_l}-deadbeef01234567"
    )
    assert (
        portal_object_prefix(repo_id=5, commit_sha=sha, build_id="DeadBeef01234567", repo_slug="acme/payments")
        == f"portals/acme__payments--5/{sha_l}-deadbeef01234567"
    )
    assert (
        portal_object_key(repo_id=5, commit_sha=sha, relative_path="index.html") == f"portals/repo-5/{sha_l}/index.html"
    )
    assert (
        portal_object_key(
            repo_id=5,
            commit_sha=sha,
            relative_path="assets/portal-a09faa7e733a.js",
            build_id="build_01-abc",
            repo_slug="org/sub/portal",
        )
        == f"portals/org__sub__portal--5/{sha_l}-build_01-abc/assets/portal-a09faa7e733a.js"
    )

    # validate_portal_prefix accepts legacy and self-describing immutable prefixes (with optional single trailing '/')
    assert validate_portal_prefix(f"portals/repo-5/{sha_l}", repo_id=5, commit_sha=sha) == f"portals/repo-5/{sha_l}"
    assert validate_portal_prefix(f"portals/repo-5/{sha_l}/", repo_id=5, commit_sha=sha) == f"portals/repo-5/{sha_l}"
    assert (
        validate_portal_prefix(f"portals/repo-5/{sha_l}-deadbeef01234567", repo_id=5, commit_sha=sha)
        == f"portals/repo-5/{sha_l}-deadbeef01234567"
    )
    assert (
        validate_portal_prefix(f"portals/repo-5/{sha_l}-deadbeef01234567/", repo_id=5, commit_sha=sha)
        == f"portals/repo-5/{sha_l}-deadbeef01234567"
    )
    assert (
        validate_portal_prefix(f"portals/acme__payments--5/{sha_l}", repo_id=5, commit_sha=sha)
        == f"portals/acme__payments--5/{sha_l}"
    )
    assert (
        validate_portal_prefix(f"portals/acme__payments--5/{sha_l}-deadbeef01234567/", repo_id=5, commit_sha=sha)
        == f"portals/acme__payments--5/{sha_l}-deadbeef01234567"
    )
    assert (
        validate_portal_prefix(f"portals/{'a' * 128}--5/{sha_l}-deadbeef01234567", repo_id=5, commit_sha=sha)
        == f"portals/{'a' * 128}--5/{sha_l}-deadbeef01234567"
    )

    # Reject mismatched repo, partial digit suffix, malformed slug part, mismatched sha, uppercase build_id, traversal
    for bad_prefix in (
        "",
        f"portals/repo-6/{sha_l}",
        f"portals/acme__payments--6/{sha_l}",
        f"portals/acme__payments--15/{sha_l}",
        f"portals/--5/{sha_l}",
        f"portals/.--5/{sha_l}",
        f"portals/a..b--5/{sha_l}",
        f"portals/-bad--5/{sha_l}",
        f"portals/ACME__PAYMENTS--5/{sha_l}",
        f"portals/{'a' * 129}--5/{sha_l}",
        f"portals/acme/payments--5/{sha_l}",
        f"portals/repo-5/{'b' * 40}",
        f"portals/repo-5/{sha_l}-",
        f"portals/repo-5/{sha_l}-UPPERCASE",
        f"portals/repo-5/{sha_l}-bad/extra",
        f"portals/repo-5/{sha_l}//",
        f"portals/repo-5/{sha_l}extra",
        f"portals/repo-5/{sha_l}-bad..id",
    ):
        with pytest.raises(StorageError):
            validate_portal_prefix(bad_prefix, repo_id=5, commit_sha=sha_l)

    for bad_build_id in ("", "   ", "-leading", "bad/slash", "bad.dot", "a" * 65):
        with pytest.raises(StorageError):
            portal_object_prefix(repo_id=5, commit_sha=sha_l, build_id=bad_build_id)
    with pytest.raises(StorageError):
        portal_object_prefix(repo_id=0, commit_sha=sha_l)
    with pytest.raises(StorageError):
        portal_object_prefix(repo_id=5, commit_sha="not-hex")
    with pytest.raises(StorageError):
        portal_object_prefix(repo_id=5, commit_sha=sha_l, build_id=cast(Any, 123))

    assert validate_portal_asset_path("assets/portal-a09faa7e733a.js") == "assets/portal-a09faa7e733a.js"
    assert is_immutable_portal_asset("assets/portal-a09faa7e733a.js") is True
    assert is_immutable_portal_asset("index.html") is False
    for bad_asset in (
        "",
        " index.html",
        "a/%2e%2e/secret",
        "a\\b",
        "a\x00b",
        "/leading.html",
        "trailing/",
        "/".join(["a"] * 17),
        "../escape.html",
        "dir/.hidden",
    ):
        with pytest.raises(StorageError):
            validate_portal_asset_path(bad_asset)

    assert validate_prefix("") == ""
    assert validate_prefix("models/v1/") == "models/v1/"
    for bad_pfx in (" models/", "/leading", "a\\b", "bad\x00pfx"):
        with pytest.raises(StorageError):
            validate_prefix(bad_pfx)


def test_sync_prefix_to_dir_isolates_sibling_prefixes(tmp_path: Path) -> None:
    """Verify M18: sync_prefix_to_dir normalizes prefix with trailing '/' so models/v1 never leaks models/v10."""

    async def _run() -> None:
        # 1. FilesystemSnapshotStore
        fs_store = FilesystemSnapshotStore(tmp_path / "fs-root")
        await fs_store.ensure_bucket()
        await fs_store.put_object_bytes("models/v1/weights.onnx", b"v1-weights")
        await fs_store.put_object_bytes("models/v10/secret.onnx", b"v10-secret")

        fs_dest = tmp_path / "fs-dest"
        count_fs = await fs_store.sync_prefix_to_dir("models/v1", fs_dest)
        assert count_fs == 1
        assert (fs_dest / "weights.onnx").read_bytes() == b"v1-weights"
        assert not (fs_dest / "models").exists()
        assert not (fs_dest / "secret.onnx").exists()

        # 2. S3SnapshotStore
        mock_s3 = _MockS3Server(page_size=10)
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock_s3.handler)) as client:
            s3_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="eidos-factory",
                    access_key_id="rustfsadmin",
                    secret_access_key="rustfssecret",
                ),
                http_client=client,
            )
            await s3_store.ensure_bucket()
            await s3_store.put_object_bytes("models/v1/weights.onnx", b"v1-weights")
            await s3_store.put_object_bytes("models/v10/secret.onnx", b"v10-secret")

            s3_dest = tmp_path / "s3-dest"
            count_s3 = await s3_store.sync_prefix_to_dir("models/v1", s3_dest)
            assert count_s3 == 1
            assert (s3_dest / "weights.onnx").read_bytes() == b"v1-weights"
            assert not (s3_dest / "models").exists()
            assert not (s3_dest / "secret.onnx").exists()

    asyncio.run(_run())


def test_s3_ensure_bucket_region_idempotency_and_auto_create_flags() -> None:
    """Verify H18: LocationConstraint XML outside us-east-1, 409 idempotency, S3_AUTO_CREATE_BUCKET, and SKIP_BUCKET_ENSURE."""

    async def _run() -> None:
        # 1. Non-us-east-1 sends exact CreateBucketConfiguration XML with verified SigV4 SHA-256
        seen_put_bodies: list[bytes] = []
        seen_put_types: list[str] = []

        def _eu_handler(req: httpx.Request) -> httpx.Response:
            if req.method == "HEAD":
                return httpx.Response(404)
            if req.method == "PUT":
                body = req.read()
                seen_put_bodies.append(body)
                seen_put_types.append(req.headers.get("content-type", ""))
                assert req.headers["x-amz-content-sha256"] == hashlib.sha256(body).hexdigest()
                return httpx.Response(200)
            return httpx.Response(405)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_eu_handler)) as client:
            eu_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="https://s3.eu-west-1.amazonaws.com",
                    bucket="eidos-eu-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    region="eu-west-1",
                ),
                http_client=client,
            )
            await eu_store.ensure_bucket()

        assert seen_put_bodies == [
            b'<CreateBucketConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            b"<LocationConstraint>eu-west-1</LocationConstraint>"
            b"</CreateBucketConfiguration>"
        ]
        assert seen_put_types == ["application/xml"]

        # 2. us-east-1 sends empty PUT body with EMPTY_PAYLOAD_SHA256
        us_bodies: list[bytes] = []

        def _us_handler(req: httpx.Request) -> httpx.Response:
            if req.method == "HEAD":
                return httpx.Response(404)
            body = req.read()
            us_bodies.append(body)
            assert req.headers["x-amz-content-sha256"] == EMPTY_PAYLOAD_SHA256
            return httpx.Response(200)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_us_handler)) as client:
            us_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="eidos-us-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    region="us-east-1",
                ),
                http_client=client,
            )
            await us_store.ensure_bucket()
        assert us_bodies == [b""]

        # 3. 409 BucketAlreadyOwnedByYou & BucketAlreadyExists are idempotent; other 409 errors raise
        for code, should_succeed in (
            ("BucketAlreadyOwnedByYou", True),
            ("BucketAlreadyExists", True),
            ("OperationAborted", False),
        ):

            def _conflict_handler(req: httpx.Request, err_code: str = code) -> httpx.Response:
                if req.method == "HEAD":
                    return httpx.Response(404)
                return httpx.Response(409, content=f"<Error><Code>{err_code}</Code></Error>".encode())

            async with httpx.AsyncClient(transport=httpx.MockTransport(_conflict_handler)) as client:
                c_store = S3SnapshotStore(
                    S3Config(
                        endpoint_url="http://rustfs:9000",
                        bucket="eidos-conflict",
                        access_key_id="ak",
                        secret_access_key="sk",
                        retry_base_delay_seconds=0.0,
                    ),
                    http_client=client,
                )
                if should_succeed:
                    await c_store.ensure_bucket()
                else:
                    with pytest.raises(StorageError, match="409"):
                        await c_store.ensure_bucket()

        # 4. S3_AUTO_CREATE_BUCKET=false returns cleanly on HEAD 403, raises on HEAD 404 (never issues PUT)
        methods_seen: list[str] = []

        def _forbidden_handler(req: httpx.Request) -> httpx.Response:
            methods_seen.append(req.method)
            return httpx.Response(403)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_forbidden_handler)) as client:
            ro_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="precreated-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    auto_create_bucket=False,
                ),
                http_client=client,
            )
            await ro_store.ensure_bucket()
        assert methods_seen == ["HEAD"]

        def _missing_handler(req: httpx.Request) -> httpx.Response:
            assert req.method == "HEAD"
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_missing_handler)) as client:
            no_create_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="missing-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    auto_create_bucket=False,
                ),
                http_client=client,
            )
            with pytest.raises(StorageError, match="S3_AUTO_CREATE_BUCKET"):
                await no_create_store.ensure_bucket()

        # 5. SKIP_BUCKET_ENSURE=true performs zero HTTP requests
        skip_calls: list[httpx.Request] = []

        def _fail_if_called(req: httpx.Request) -> httpx.Response:
            skip_calls.append(req)
            return httpx.Response(500)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_fail_if_called)) as client:
            skip_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="skipped-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    skip_bucket_ensure=True,
                ),
                http_client=client,
            )
            await skip_store.ensure_bucket()
        assert skip_calls == []

    asyncio.run(_run())


def test_s3_retries_multipart_pagination_and_env_config(tmp_path: Path) -> None:
    """Verify M19 + L-INF-5: S3Config.from_env, transient retries, multipart uploads + abort, and list_objects caps."""
    # 1. S3Config.from_env wires S3_SESSION_TOKEN, S3_TIMEOUT_SECONDS, S3_AUTO_CREATE_BUCKET, SKIP_BUCKET_ENSURE, etc.
    cfg = S3Config.from_env(
        {
            "S3_ENDPOINT_URL": "https://s3.eu-central-1.amazonaws.com",
            "S3_BUCKET": "factory-prod",
            "S3_ACCESS_KEY_ID": "ASIAEXAMPLE",
            "S3_SECRET_ACCESS_KEY": "secret-key-val",
            "S3_SESSION_TOKEN": "sts-session-token-123",
            "S3_REGION": "eu-central-1",
            "S3_FORCE_PATH_STYLE": "false",
            "S3_TIMEOUT_SECONDS": "45.5",
            "S3_MAX_RETRIES": "4",
            "S3_MULTIPART_THRESHOLD_BYTES": "1048576",
            "S3_MULTIPART_PART_SIZE_BYTES": "524288",
            "S3_MAX_LIST_PAGES": "250",
            "S3_MAX_LIST_OBJECTS": "5000",
            "S3_AUTO_CREATE_BUCKET": "false",
            "SKIP_BUCKET_ENSURE": "true",
        }
    )
    assert cfg.session_token == "sts-session-token-123"
    assert cfg.timeout_seconds == 45.5
    assert cfg.max_retries == 4
    assert cfg.multipart_threshold_bytes == 1048576
    assert cfg.multipart_part_size_bytes == 524288
    assert cfg.max_list_pages == 250
    assert cfg.max_list_objects == 5000
    assert cfg.auto_create_bucket is False
    assert cfg.skip_bucket_ensure is True

    for bad_env_override in (
        {"S3_TIMEOUT_SECONDS": "0"},
        {"S3_TIMEOUT_SECONDS": "not-a-float"},
        {"S3_MAX_RETRIES": "99"},
        {"S3_MAX_RETRIES": "abc"},
        {"S3_MULTIPART_THRESHOLD_BYTES": "0"},
        {"S3_REGION": "bad<xml>region"},
        {"S3_ENDPOINT_URL": "http://rustfs:99999"},
        {"S3_PUBLIC_ENDPOINT_URL": "http://public:99999"},
    ):
        base_env = {
            "S3_ENDPOINT_URL": "http://rustfs:9000",
            "S3_BUCKET": "valid-bucket",
            "S3_ACCESS_KEY_ID": "ak",
            "S3_SECRET_ACCESS_KEY": "sk",
        }
        base_env.update(bad_env_override)
        with pytest.raises(StorageError):
            S3Config.from_env(base_env)

    # 2. Transient 503 / 429 / TransportError retries succeed on GET, HEAD, PUT, DELETE, and list_objects
    async def _run_retries() -> None:
        attempts: dict[str, int] = {}

        def _flaky_handler(req: httpx.Request) -> httpx.Response:
            tag = f"{req.method}:{urlsplit(str(req.url)).path}:{urlsplit(str(req.url)).query}"
            attempts[tag] = attempts.get(tag, 0) + 1
            count = attempts[tag]
            if count == 1:
                raise httpx.ConnectError("transient connect reset", request=req)
            if count == 2:
                return httpx.Response(503, text="slow down")
            if req.method == "PUT":
                body = req.read()
                assert req.headers["x-amz-content-sha256"] == hashlib.sha256(body).hexdigest()
                return httpx.Response(200, headers={"ETag": '"ok-etag"'})
            if req.method == "HEAD":
                return httpx.Response(200, headers={"Content-Length": "5", "ETag": '"ok-etag"'})
            if req.method == "GET" and "list-type=2" in str(req.url):
                return httpx.Response(
                    200,
                    content=b"<ListBucketResult><IsTruncated>false</IsTruncated></ListBucketResult>",
                )
            if req.method == "GET":
                return httpx.Response(200, content=b"hello")
            if req.method == "DELETE":
                return httpx.Response(204)
            return httpx.Response(405)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_flaky_handler)) as client:
            store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="flaky-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    max_retries=3,
                    retry_base_delay_seconds=0.001,
                ),
                http_client=client,
            )
            f = tmp_path / "retry-src.bin"
            f.write_bytes(b"hello")
            assert (await store.put_object_file("k/file.bin", f)).size_bytes == 5
            assert (await store.put_object_bytes("k/bytes.bin", b"hello")).size_bytes == 5
            head = await store.head_object("k/bytes.bin")
            assert head is not None and head.size_bytes == 5
            dl_path = tmp_path / "retry-dl.bin"
            assert (await store.get_object_to_file("k/bytes.bin", dl_path)).size_bytes == 5
            assert dl_path.read_bytes() == b"hello"
            assert await store.list_objects("k/") == []
            assert await store.delete_object("k/bytes.bin") is True

    asyncio.run(_run_retries())

    # 3. S3 Multipart Upload (file + bytes) and Abort on failure
    async def _run_multipart() -> None:
        uploads: dict[str, dict[int, bytes]] = {}
        completed: dict[str, bytes] = {}
        aborted: list[str] = []
        fail_part_2 = False
        fail_complete_xml_error = False

        def _mp_handler(req: httpx.Request) -> httpx.Response:
            parsed = urlsplit(str(req.url))
            key = "/".join(unquote(p) for p in parsed.path.lstrip("/").split("/")[1:])
            qs = parse_qs(parsed.query, keep_blank_values=True)
            if req.method == "POST" and "uploads" in qs:
                uid = f"upload-{len(uploads) + 1}"
                uploads[uid] = {}
                return httpx.Response(
                    200,
                    content=f"<InitiateMultipartUploadResult><UploadId>{uid}</UploadId></InitiateMultipartUploadResult>".encode(),
                )
            if req.method == "PUT" and "partNumber" in qs and "uploadId" in qs:
                uid = qs["uploadId"][0]
                pnum = int(qs["partNumber"][0])
                body = req.read()
                assert req.headers["x-amz-content-sha256"] == hashlib.sha256(body).hexdigest()
                if fail_part_2 and pnum == 2:
                    return httpx.Response(400, text="bad part")
                uploads[uid][pnum] = body
                etag = hashlib.md5(body, usedforsecurity=False).hexdigest()
                return httpx.Response(200, headers={"ETag": f'"{etag}"'})
            if req.method == "POST" and "uploadId" in qs:
                uid = qs["uploadId"][0]
                if fail_complete_xml_error:
                    return httpx.Response(
                        200,
                        content=b"<Error><Code>InternalError</Code><Message>merge failed</Message></Error>",
                    )
                assembled = b"".join(uploads[uid][n] for n in sorted(uploads[uid]))
                completed[key] = assembled
                return httpx.Response(
                    200,
                    content=f'<CompleteMultipartUploadResult><ETag>"mp-{len(uploads[uid])}"</ETag></CompleteMultipartUploadResult>'.encode(),
                )
            if req.method == "DELETE" and "uploadId" in qs:
                aborted.append(qs["uploadId"][0])
                return httpx.Response(204)
            return httpx.Response(405)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_mp_handler)) as client:
            mp_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="mp-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    multipart_threshold_bytes=500,
                    multipart_part_size_bytes=200,
                    retry_base_delay_seconds=0.0,
                ),
                http_client=client,
            )
            big_payload = b"0123456789" * 105  # 1050 bytes -> 6 parts (5x200 + 50)
            big_file = tmp_path / "weights.onnx"
            big_file.write_bytes(big_payload)
            meta_file = await mp_store.put_object_file(
                "models/weights.onnx",
                big_file,
                content_sha256=hashlib.sha256(big_payload).hexdigest(),
            )
            assert meta_file.size_bytes == len(big_payload)
            assert meta_file.etag == "mp-6"
            assert completed["models/weights.onnx"] == big_payload

            meta_bytes = await mp_store.put_object_bytes("models/bytes.bin", big_payload)
            assert meta_bytes.size_bytes == len(big_payload)
            assert completed["models/bytes.bin"] == big_payload

            # Wrong expected sha256 aborts multipart upload
            with pytest.raises(StorageError, match="changed"):
                await mp_store.put_object_file("models/mismatch.bin", big_file, content_sha256="0" * 64)
            assert len(aborted) == 1

            # Mid-upload part failure aborts multipart upload
            fail_part_2 = True
            with pytest.raises(StorageError, match="UploadPart 2"):
                await mp_store.put_object_file("models/fail-part.bin", big_file)
            assert len(aborted) == 2
            fail_part_2 = False

            # HTTP 200 <Error> on CompleteMultipartUpload raises and aborts
            fail_complete_xml_error = True
            with pytest.raises(StorageError, match="InternalError"):
                await mp_store.put_object_bytes("models/fail-complete.bin", big_payload)
            assert len(aborted) == 3

    asyncio.run(_run_multipart())

    # 4. Bounded pagination guards on list_objects (max pages, max objects, stuck continuation token)
    async def _run_pagination_guards() -> None:
        # Page limit exceeded
        def _infinite_pages(req: httpx.Request) -> httpx.Response:
            qs = parse_qs(urlsplit(str(req.url)).query)
            tok = int(qs.get("continuation-token", ["0"])[0])
            nxt = tok + 1
            xml = (
                "<ListBucketResult><IsTruncated>true</IsTruncated>"
                f"<NextContinuationToken>{nxt}</NextContinuationToken>"
                f"<Contents><Key>k/{tok}</Key><Size>1</Size></Contents>"
                "</ListBucketResult>"
            )
            return httpx.Response(200, content=xml.encode())

        async with httpx.AsyncClient(transport=httpx.MockTransport(_infinite_pages)) as client:
            page_capped = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="cap-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    max_list_pages=2,
                    retry_base_delay_seconds=0.0,
                ),
                http_client=client,
            )
            with pytest.raises(StorageError, match="maximum page limit"):
                await page_capped.list_objects("k/")

            obj_capped = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="cap-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    max_list_pages=10,
                    max_list_objects=2,
                    retry_base_delay_seconds=0.0,
                ),
                http_client=client,
            )
            with pytest.raises(StorageError, match="maximum object limit"):
                await obj_capped.list_objects("k/")

        # Repeated continuation token loop guard
        def _stuck_token(_req: httpx.Request) -> httpx.Response:
            xml = (
                "<ListBucketResult><IsTruncated>true</IsTruncated>"
                "<NextContinuationToken>same-tok</NextContinuationToken>"
                "<Contents><Key>k/1</Key><Size>1</Size></Contents>"
                "</ListBucketResult>"
            )
            return httpx.Response(200, content=xml.encode())

        async with httpx.AsyncClient(transport=httpx.MockTransport(_stuck_token)) as client:
            stuck_store = S3SnapshotStore(
                S3Config(
                    endpoint_url="http://rustfs:9000",
                    bucket="cap-bucket",
                    access_key_id="ak",
                    secret_access_key="sk",
                    max_list_pages=10,
                    retry_base_delay_seconds=0.0,
                ),
                http_client=client,
            )
            with pytest.raises(StorageError, match="repeated continuation token"):
                await stuck_store.list_objects("k/")

    asyncio.run(_run_pagination_guards())


def test_sigv4_header_merge_query_plus_and_ipv6_path_style() -> None:
    """Verify L-API-6: mixed-case header merge, RFC 3986 '+' query signing, and IPv6 literal path-style URLs."""
    creds = SigV4Credentials(
        access_key_id="AKIAEXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
    )
    fixed_time = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)

    # 1. Duplicate mixed-case headers merge deterministically with sorted values joined by ','
    hdrs_a = sign_s3_request(
        "GET",
        "https://s3.example.com/bucket/key",
        credentials=creds,
        headers={"X-Amz-Meta-Tag": "zebra", "x-amz-meta-tag": "alpha", "Host": "ignored.invalid"},
        now=fixed_time,
    )
    hdrs_b = sign_s3_request(
        "GET",
        "https://s3.example.com/bucket/key",
        credentials=creds,
        headers={"x-amz-meta-tag": "alpha", "X-Amz-Meta-Tag": "zebra"},
        now=fixed_time,
    )
    assert hdrs_a["Authorization"] == hdrs_b["Authorization"]
    assert hdrs_a["X-Amz-Meta-Tag"] == "alpha,zebra"
    assert "x-amz-meta-tag" not in hdrs_a
    assert hdrs_a["Host"] == "s3.example.com"

    # 2. Query string literal '+' is preserved as %2B (NOT converted to space/%20 via parse_qsl)
    sig_literal_plus = sign_s3_request(
        "GET",
        "https://s3.example.com/bucket?list-type=2&continuation-token=abc+def%20ghi",
        credentials=creds,
        now=fixed_time,
    )
    sig_encoded_plus = sign_s3_request(
        "GET",
        "https://s3.example.com/bucket?list-type=2&continuation-token=abc%2Bdef%20ghi",
        credentials=creds,
        now=fixed_time,
    )
    sig_space = sign_s3_request(
        "GET",
        "https://s3.example.com/bucket?list-type=2&continuation-token=abc%20def%20ghi",
        credentials=creds,
        now=fixed_time,
    )
    assert sig_literal_plus["Authorization"] == sig_encoded_plus["Authorization"]
    assert sig_literal_plus["Authorization"] != sig_space["Authorization"]

    pre_plus = presign_s3_get_url(
        "https://s3.example.com/bucket/key?versionId=a+b",
        credentials=creds,
        expires_seconds=60,
        now=fixed_time,
    )
    assert "versionId=a%2Bb" in pre_plus
    assert "versionId=a%20b" not in pre_plus

    # 3. IPv6 literal host forces bracketed path-style URL even when force_path_style=False
    ipv6_store = S3SnapshotStore(
        S3Config(
            endpoint_url="http://[::1]:9000",
            bucket="my-bucket",
            access_key_id="ak",
            secret_access_key="sk",
            force_path_style=False,
        )
    )
    presigned_v6 = ipv6_store.presign_get_url("snapshots/a.zst", expires_seconds=60)
    assert presigned_v6.startswith("http://[::1]:9000/my-bucket/snapshots/a.zst?")
    v6_headers = sign_s3_request(
        "GET", "http://[::1]:9000/my-bucket/snapshots/a.zst", credentials=creds, now=fixed_time
    )
    assert v6_headers["Host"] == "[::1]:9000"
