"""Unit tests for direct Harrier ONNX engine, GQA pruning, httpx downloader, and stdio worker."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import math
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import numpy as np
import orjson
import pytest

from svc_embed.services import harrier as harrier_mod
from svc_embed.services.harrier import (
    HARRIER_DOC_MAX_LENGTH,
    HARRIER_EMBEDDING_DIM,
    HARRIER_MODEL_ID,
    HARRIER_PAD_TOKEN,
    HARRIER_PAD_TOKEN_ID,
    HARRIER_STS_INSTRUCTION,
    HarrierArtifactError,
    HarrierEmbeddingEngine,
    _encode_varint,
    _ensure_pruned_onnx_graph,
    _strip_unused_gqa_outputs,
    detect_available_cpus,
    detect_installed_variant,
    download_harrier_artifacts,
    format_harrier_query,
    resolve_onnx_intra_op_threads,
)
from svc_embed.services.harrier import main as harrier_main


def _encode_proto_field(field_num: int, wire_type: int, payload: bytes) -> bytes:
    tag = _encode_varint((field_num << 3) | wire_type)
    if wire_type == 2:
        return tag + _encode_varint(len(payload)) + payload
    return tag + payload


def _build_synthetic_gqa_onnx(output_names: tuple[str, ...]) -> bytes:
    node = b"".join(_encode_proto_field(2, 2, name.encode("utf-8")) for name in output_names)
    node += _encode_proto_field(3, 2, b"gqa_node")
    graph = _encode_proto_field(1, 2, node) + _encode_proto_field(2, 2, b"main")
    return _encode_proto_field(7, 2, graph) + _encode_proto_field(1, 0, _encode_varint(10))


def _write_minimal_model_files(model_dir: Path, *, variant: str = "quantized") -> None:
    onnx_name = {
        "quantized": "onnx/model_quantized.onnx",
        "fp16": "onnx/model_fp16.onnx",
        "fp32": "onnx/model.onnx",
    }[variant]
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (model_dir / "tokenizer.json").write_bytes(b'{"vocab":{}}')
    (model_dir / onnx_name).write_bytes(
        _build_synthetic_gqa_onnx(("out_0", "l0/present_k_dummy", "l0/present_v_dummy"))
    )
    (model_dir / f"{onnx_name}_data").write_bytes(b"weights")
    if variant == "fp32":
        (model_dir / f"{onnx_name}_data_1").write_bytes(b"weights_1")


def test_format_query_and_gqa_pruning(tmp_path: Path) -> None:
    """Verify canonical sts_query prefix formatting and dead GQA KV-cache protobuf stripping."""
    assert format_harrier_query("hello world") == f"{HARRIER_STS_INSTRUCTION}hello world"
    already = "Instruct: Custom prompt\nQuery: hi"
    assert format_harrier_query(already) == already

    unchanged = _build_synthetic_gqa_onnx(("out_0", "other_out"))
    assert _strip_unused_gqa_outputs(unchanged) == unchanged

    raw_onnx = _build_synthetic_gqa_onnx(("out_0", "layer0/present_k_dummy", "layer0/present_v_dummy"))
    pruned = _strip_unused_gqa_outputs(raw_onnx)
    assert b"present_k_dummy" not in pruned
    assert b"present_v_dummy" not in pruned
    assert b"out_0" in pruned
    assert _strip_unused_gqa_outputs(pruned) == pruned

    onnx_path = tmp_path / "onnx" / "model_quantized.onnx"
    onnx_path.parent.mkdir(parents=True)
    onnx_path.write_bytes(raw_onnx)
    pruned_path = _ensure_pruned_onnx_graph(onnx_path)
    assert pruned_path.name == "model_quantized.pruned.onnx"
    assert pruned_path.is_file()
    # Second call reuses cached sibling pruned graph; passing .pruned.onnx is a no-op.
    assert _ensure_pruned_onnx_graph(pruned_path) == pruned_path
    assert _ensure_pruned_onnx_graph(onnx_path) == pruned_path

    # Untouched graph returns original path without writing sibling.
    plain_path = tmp_path / "onnx" / "plain.onnx"
    plain_path.write_bytes(unchanged)
    assert _ensure_pruned_onnx_graph(plain_path) == plain_path

    # Truncated protobuf containing present_k_dummy raises ValueError and falls back cleanly without writing sibling.
    truncated = _encode_proto_field(7, 2, b"present_k_dummy_tail")[:-2]
    with pytest.raises(ValueError, match="Truncated protobuf"):
        _strip_unused_gqa_outputs(truncated)
    trunc_raw = _encode_proto_field(7, 2, b"")[:-1] + _encode_varint(100) + b"x" + b"present_k_dummy"
    with pytest.raises(ValueError, match="Truncated protobuf"):
        _strip_unused_gqa_outputs(trunc_raw)
    trunc_path = tmp_path / "onnx" / "trunc.onnx"
    trunc_path.write_bytes(trunc_raw)
    assert _ensure_pruned_onnx_graph(trunc_path) == trunc_path
    assert not trunc_path.with_name("trunc.pruned.onnx").exists()

    # Symlinked sibling *.pruned.onnx is ignored and falls back to original path.
    sym_src = tmp_path / "onnx" / "sym_src.onnx"
    sym_src.write_bytes(raw_onnx)
    sym_target = tmp_path / "outside.onnx"
    sym_target.write_bytes(b"outside")
    sym_src.with_name("sym_src.pruned.onnx").symlink_to(sym_target)
    assert _ensure_pruned_onnx_graph(sym_src) == sym_src


def test_detect_variant_and_engine_encoding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify variant detection, symlink rejection, tokenizers 0.x/1.x config, and L2-normalized output."""
    assert detect_installed_variant(tmp_path / "missing") is None

    model_dir = tmp_path / "models"
    _write_minimal_model_files(model_dir, variant="quantized")
    _write_minimal_model_files(model_dir, variant="fp16")
    assert detect_installed_variant(model_dir, preferred_variant="fp16") == "onnx/model_fp16.onnx"
    assert detect_installed_variant(model_dir) == "onnx/model_quantized.onnx"

    # Symlinked artifact is rejected.
    sym_dir = tmp_path / "sym-models"
    (sym_dir / "onnx").mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"{}")
    (sym_dir / "tokenizer.json").symlink_to(outside)
    with pytest.raises(FileNotFoundError, match="tokenizer"):
        HarrierEmbeddingEngine(sym_dir).load()

    recorded: dict[str, Any] = {}

    class _FakeSessionOptions:
        intra_op_num_threads = 0
        inter_op_num_threads = 0
        enable_cpu_mem_arena = True
        enable_mem_pattern = True
        graph_optimization_level = None

    class _FakeSession:
        def __init__(self, path: str, sess_options: Any, providers: list[str]) -> None:
            recorded["onnx_path"] = path
            recorded["providers"] = providers
            recorded["opt_level"] = sess_options.graph_optimization_level
            recorded["intra_op_num_threads"] = sess_options.intra_op_num_threads
            recorded["inter_op_num_threads"] = sess_options.inter_op_num_threads

        def run(self, outputs: list[str], feeds: dict[str, Any]) -> tuple[np.ndarray]:
            recorded["outputs"] = outputs
            recorded["feeds"] = feeds
            batch = feeds["input_ids"].shape[0]
            arr = np.tile(np.array([[3.0, 4.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 2)], dtype=np.float32), (batch, 1))
            return (arr,)

    fake_ort = SimpleNamespace(
        SessionOptions=_FakeSessionOptions,
        GraphOptimizationLevel=SimpleNamespace(ORT_ENABLE_ALL="ALL", ORT_ENABLE_BASIC="BASIC"),
        InferenceSession=_FakeSession,
    )

    # tokenizers 1.x API path.
    class _FakeTokV1:
        def __init__(self) -> None:
            self.padding: Any = None
            self.truncation: Any = None

        @classmethod
        def from_file(cls, _path: str) -> _FakeTokV1:
            return cls()

        def compile(self) -> _FakeTokV1:
            recorded["v1_padding"] = self.padding
            recorded["v1_truncation"] = self.truncation
            return self

        def encode_batch(self, texts: list[str]) -> list[SimpleNamespace]:
            recorded["texts"] = list(texts)
            return [SimpleNamespace(ids=[1, 2], attention_mask=[1, 1]) for _ in texts]

    fake_tok_v1 = SimpleNamespace(
        Tokenizer=_FakeTokV1,
        Padding=lambda **kw: kw,
        Truncation=lambda **kw: kw,
    )

    def _fake_import(name: str) -> Any:
        if name == "onnxruntime":
            return fake_ort
        if name == "tokenizers":
            return fake_tok_v1
        raise ImportError(name)

    monkeypatch.setattr(harrier_mod, "importlib", SimpleNamespace(import_module=_fake_import))
    engine = HarrierEmbeddingEngine(model_dir, variant="quantized", intra_op_threads=3)
    assert engine.encode_texts([], is_query=True) == []
    blobs = engine.encode_texts(["search term"], is_query=True)
    assert len(blobs) == 1
    assert recorded["texts"] == [f"{HARRIER_STS_INSTRUCTION}search term"]
    assert recorded["intra_op_num_threads"] == 3
    assert recorded["inter_op_num_threads"] == 1
    assert recorded["v1_padding"] == {
        "direction": "right",
        "pad_id": HARRIER_PAD_TOKEN_ID,
        "pad_token": HARRIER_PAD_TOKEN,
    }
    assert recorded["v1_truncation"] == {"max_length": HARRIER_DOC_MAX_LENGTH}
    assert recorded["providers"] == ["CPUExecutionProvider"]
    assert recorded["opt_level"] == "BASIC"
    assert recorded["onnx_path"].endswith("model_quantized.pruned.onnx")
    vals = struct.unpack(f"<{HARRIER_EMBEDDING_DIM}f", blobs[0])
    assert vals[0] == pytest.approx(0.6)
    assert vals[1] == pytest.approx(0.8)

    # tokenizers 0.x API path + fp32 ORT_ENABLE_ALL.
    _write_minimal_model_files(model_dir, variant="fp32")

    class _FakeTokV0:
        @classmethod
        def from_file(cls, _path: str) -> _FakeTokV0:
            return cls()

        def enable_padding(self, **kw: Any) -> None:
            recorded["v0_padding"] = kw

        def enable_truncation(self, **kw: Any) -> None:
            recorded["v0_truncation"] = kw

        def encode_batch(self, texts: list[str]) -> list[SimpleNamespace]:
            recorded["v0_texts"] = list(texts)
            return [SimpleNamespace(ids=[1], attention_mask=[1]) for _ in texts]

    fake_tok_v0 = SimpleNamespace(Tokenizer=_FakeTokV0)
    monkeypatch.setattr(
        harrier_mod,
        "importlib",
        SimpleNamespace(import_module=lambda name: fake_ort if name == "onnxruntime" else fake_tok_v0),
    )
    fp32_engine = HarrierEmbeddingEngine(model_dir, variant="fp32")
    fp32_engine.encode_texts(["doc body"], is_query=False)
    assert recorded["v0_texts"] == ["doc body"]
    assert recorded["v0_padding"]["pad_id"] == HARRIER_PAD_TOKEN_ID
    assert recorded["v0_truncation"]["max_length"] == HARRIER_DOC_MAX_LENGTH
    assert recorded["opt_level"] == "ALL"

    # Reject wrong embedding shape or non-finite values from ONNX Runtime.
    class _BadShapeSession(_FakeSession):
        def run(self, outputs: list[str], feeds: dict[str, Any]) -> tuple[np.ndarray]:
            return (np.zeros((1, 4), dtype=np.float32),)

    class _NonFiniteSession(_FakeSession):
        def run(self, outputs: list[str], feeds: dict[str, Any]) -> tuple[np.ndarray]:
            arr = np.zeros((1, HARRIER_EMBEDDING_DIM), dtype=np.float32)
            arr[0, 0] = float("nan")
            return (arr,)

    bad_shape_engine = HarrierEmbeddingEngine(model_dir, variant="quantized")
    bad_shape_engine._tokenizer = _FakeTokV0()
    bad_shape_engine._session = _BadShapeSession(
        "",
        _FakeSessionOptions(),
        ["CPUExecutionProvider"],
    )
    with pytest.raises(RuntimeError, match="unexpected embedding shape"):
        bad_shape_engine.encode_texts(["x"])

    bad_val_engine = HarrierEmbeddingEngine(model_dir, variant="quantized")
    bad_val_engine._tokenizer = _FakeTokV0()
    bad_val_engine._session = _NonFiniteSession(
        "",
        _FakeSessionOptions(),
        ["CPUExecutionProvider"],
    )
    with pytest.raises(RuntimeError, match="non-finite"):
        bad_val_engine.encode_texts(["x"])


def test_real_tokenizers_v1_right_padding_and_truncation() -> None:
    """Smoke-test the installed tokenizers 1.x Padding/Truncation/compile() API without mocks."""
    import tokenizers

    tok = tokenizers.Tokenizer(
        tokenizers.models.WordLevel(
            vocab={"a": 0, "b": 1, "c": 2, HARRIER_PAD_TOKEN: HARRIER_PAD_TOKEN_ID},
            unk_token=HARRIER_PAD_TOKEN,
        )
    )
    tok.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tok.padding = tokenizers.Padding(
        direction="right",
        pad_id=HARRIER_PAD_TOKEN_ID,
        pad_token=HARRIER_PAD_TOKEN,
    )
    tok.truncation = tokenizers.Truncation(max_length=2)
    compiled = tok.compile()
    encoded = compiled.encode_batch(["a", "a b c"])
    assert [e.ids for e in encoded] == [[0, HARRIER_PAD_TOKEN_ID], [0, 1]]
    assert [e.attention_mask for e in encoded] == [[1, 0], [1, 1]]


def test_download_harrier_artifacts_guards_and_verification(tmp_path: Path) -> None:
    """Verify redirect safety, Content-Length/size/SHA-256 checks, caching, --force, and URL validation."""
    payloads = {
        "config.json": b'{"ok":true}',
        "tokenizer.json": b'{"vocab":{}}',
        "tokenizer_config.json": b"{}",
        "onnx/model_quantized.onnx": b"graph-bytes",
        "onnx/model_quantized.onnx_data": b"weights-bytes",
    }
    manifest = {rel: (len(data), hashlib.sha256(data).hexdigest()) for rel, data in payloads.items()}
    requests_seen: list[str] = []
    accept_encodings: list[str | None] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(str(request.url))
        accept_encodings.append(request.headers.get("accept-encoding"))
        if request.url.path.endswith("/config.json") and request.url.host == "mirror.example":
            return httpx.Response(302, headers={"Location": "https://cdn.example/files/config.json"})
        if request.url.host == "cdn.example" and request.url.path == "/files/config.json":
            data = payloads["config.json"]
            return httpx.Response(200, headers={"Content-Length": str(len(data))}, content=data)
        for rel, data in payloads.items():
            if request.url.path.endswith(f"/{rel}"):
                return httpx.Response(200, headers={"Content-Length": str(len(data))}, content=data)
        return httpx.Response(404)

    out_dir = tmp_path / "dl"
    with httpx.Client(transport=httpx.MockTransport(_handler), follow_redirects=False) as client:
        model_dir, model_id, rev, allowed = download_harrier_artifacts(
            out_dir,
            variant="quantized",
            base_url="https://mirror.example/harrier",
            expected_manifest=manifest,
            http_client=client,
        )
        assert model_dir == out_dir.resolve()
        assert model_id == HARRIER_MODEL_ID
        assert rev is None
        assert allowed == frozenset(payloads)
        assert accept_encodings and all(v == "identity" for v in accept_encodings)
        for rel, data in payloads.items():
            assert (out_dir / rel).read_bytes() == data

        # Second call skips already verified files (0 new HTTP requests).
        requests_seen.clear()
        download_harrier_artifacts(
            out_dir,
            variant="quantized",
            base_url="https://mirror.example/harrier",
            expected_manifest=manifest,
            http_client=client,
        )
        assert requests_seen == []

        # force=True re-downloads every artifact.
        download_harrier_artifacts(
            out_dir,
            variant="quantized",
            force=True,
            base_url="https://mirror.example/harrier",
            expected_manifest=manifest,
            http_client=client,
        )
        assert len(requests_seen) >= len(payloads)

    # HTTPS -> HTTP downgrade redirect rejected.
    with (
        httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(302, headers={"Location": "http://insecure.example/config.json"})
            ),
            follow_redirects=False,
        ) as downgrade_client,
        pytest.raises(HarrierArtifactError, match="HTTPS-to-HTTP"),
    ):
        download_harrier_artifacts(
            tmp_path / "dl-downgrade",
            base_url="https://mirror.example/harrier",
            expected_manifest=manifest,
            http_client=downgrade_client,
        )

    # SHA-256 mismatch rejected without leaving temp files behind.
    bad_manifest = dict(manifest)
    bad_manifest["config.json"] = (len(payloads["config.json"]), "0" * 64)
    bad_dir = tmp_path / "dl-bad-sha"
    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=payloads["config.json"])),
            follow_redirects=False,
        ) as bad_client,
        pytest.raises(HarrierArtifactError, match="SHA-256 verification failed"),
    ):
        download_harrier_artifacts(
            bad_dir,
            base_url="https://mirror.example/harrier",
            expected_manifest=bad_manifest,
            http_client=bad_client,
        )
    assert not (bad_dir / "config.json").exists()
    assert not list(bad_dir.rglob("*.part"))

    # HTTP error, invalid URL, unsupported variant, and symlink target rejected.
    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda _req: httpx.Response(500)),
            follow_redirects=False,
        ) as err_client,
        pytest.raises(HarrierArtifactError, match="HTTP 500"),
    ):
        download_harrier_artifacts(
            tmp_path / "dl-500",
            base_url="https://mirror.example/harrier",
            expected_manifest=manifest,
            http_client=err_client,
        )

    for bad_url in (
        "file:///etc/passwd",
        "https://user:pass@mirror.example/m",
        "https://mirror.example/m?x=1",
        "https://mirror.example:99999/m",
    ):
        with pytest.raises(HarrierArtifactError):
            download_harrier_artifacts(tmp_path / "dl-bad-url", base_url=bad_url, expected_manifest=manifest)

    with pytest.raises(ValueError, match="Unsupported Harrier ONNX variant"):
        download_harrier_artifacts(tmp_path / "dl-var", variant="int4")

    sym_dl = tmp_path / "dl-sym"
    sym_dl.mkdir()
    outside = tmp_path / "outside-target"
    outside.write_bytes(b"keep")
    (sym_dl / "config.json").symlink_to(outside)
    with pytest.raises(HarrierArtifactError, match="symlink"):
        download_harrier_artifacts(
            sym_dl,
            base_url="https://mirror.example/harrier",
            expected_manifest=manifest,
        )

    # Gzip-encoded response with compressed Content-Length succeeds (proxy ignoring Accept-Encoding: identity).
    big_config = b'{"ok":true,"pad":"' + (b"x" * 2048) + b'"}'
    gz_config = gzip.compress(big_config)
    assert len(gz_config) < len(big_config)
    gz_payloads = {**payloads, "config.json": big_config}
    gz_manifest = {rel: (len(data), hashlib.sha256(data).hexdigest()) for rel, data in gz_payloads.items()}

    def _gz_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("accept-encoding") == "identity"
        if request.url.path.endswith("/config.json"):
            return httpx.Response(
                200,
                headers={"Content-Encoding": "gzip", "Content-Length": str(len(gz_config))},
                content=gz_config,
            )
        for rel, data in gz_payloads.items():
            if request.url.path.endswith(f"/{rel}"):
                return httpx.Response(200, headers={"Content-Length": str(len(data))}, content=data)
        return httpx.Response(404)

    gz_dir = tmp_path / "dl-gz"
    with httpx.Client(transport=httpx.MockTransport(_gz_handler), follow_redirects=True) as gz_client:
        download_harrier_artifacts(
            gz_dir,
            base_url="https://mirror.example/harrier",
            expected_manifest=gz_manifest,
            http_client=gz_client,
        )
    assert (gz_dir / "config.json").read_bytes() == big_config

    # Redirect loop, missing Location, bad scheme, embedded creds, and invalid chars rejected.
    for resp, match in (
        (httpx.Response(302, headers={"Location": "https://mirror.example/harrier/config.json"}), "Too many redirects"),
        (httpx.Response(302), "missing Location"),
        (httpx.Response(302, headers={"Location": "file:///etc/passwd"}), "unsupported URL scheme"),
        (httpx.Response(302, headers={"Location": "https://u:p@cdn.example/c"}), "embedded credentials"),
        (httpx.Response(302, headers={"Location": "https://cdn.example/a\\b"}), "invalid Location"),
    ):
        with (
            httpx.Client(transport=httpx.MockTransport(lambda _req, r=resp: r), follow_redirects=True) as redir_client,
            pytest.raises(HarrierArtifactError, match=match),
        ):
            download_harrier_artifacts(
                tmp_path / "dl-redir",
                base_url="https://mirror.example/harrier",
                expected_manifest=manifest,
                http_client=redir_client,
            )

    # Truncated download, 0-byte download, oversized stream, and size mismatch rejected.
    for resp, match in (
        (httpx.Response(200, headers={"Content-Length": "999"}, content=b"short"), "Truncated download"),
        (httpx.Response(200, headers={"Content-Length": "0"}, content=b""), "empty"),
        (httpx.Response(200, content=b"x" * (len(payloads["config.json"]) + 10)), "Size mismatch"),
        (httpx.Response(200, content=b"x"), "Size mismatch"),
    ):
        with (
            httpx.Client(transport=httpx.MockTransport(lambda _req, r=resp: r), follow_redirects=False) as edge_client,
            pytest.raises(HarrierArtifactError, match=match),
        ):
            download_harrier_artifacts(
                tmp_path / "dl-edge",
                base_url="https://mirror.example/harrier",
                expected_manifest=manifest,
                http_client=edge_client,
            )

    # Symlinked target_dir and symlinked onnx/ parent dir are rejected without writing outside.
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    sym_target_dir = tmp_path / "sym-target-dir"
    sym_target_dir.symlink_to(outside_dir)
    with pytest.raises(HarrierArtifactError, match="symlink target directory"):
        download_harrier_artifacts(
            sym_target_dir,
            base_url="https://mirror.example/harrier",
            expected_manifest=manifest,
        )
    parent_with_sym_onnx = tmp_path / "sym-onnx-parent"
    parent_with_sym_onnx.mkdir()
    (parent_with_sym_onnx / "onnx").symlink_to(outside_dir)
    with pytest.raises(HarrierArtifactError, match="symlink directory"):
        download_harrier_artifacts(
            parent_with_sym_onnx,
            base_url="https://mirror.example/harrier",
            expected_manifest=manifest,
        )
    assert list(outside_dir.iterdir()) == []

    with pytest.raises(ValueError, match="finite"):
        download_harrier_artifacts(tmp_path / "dl-nan", timeout_seconds=math.nan)
    for bad_timeout in (0, 0.0, -5.0, math.inf, -math.inf, True):
        with pytest.raises(ValueError, match="finite positive"):
            download_harrier_artifacts(
                tmp_path / "dl-bad-timeout",
                timeout_seconds=cast(Any, bad_timeout),
            )


def test_harrier_stdio_worker_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify persistent stdio JSON-lines handshake, embed, error handling, shutdown, and load failure."""

    class _FakeEngine:
        def __init__(self, *, fail_load: bool = False) -> None:
            self.fail_load = fail_load

        def load(self) -> None:
            if self.fail_load:
                raise RuntimeError("missing weights \ud800")

        def encode_texts(self, texts: list[str], *, is_query: bool = False) -> list[bytes]:
            if texts == ["boom"]:
                raise RuntimeError("ort crash")
            tag = 1.0 if is_query else 0.5
            return [
                struct.pack(f"<{HARRIER_EMBEDDING_DIM}f", tag, float(len(t)), *([0.0] * (HARRIER_EMBEDDING_DIM - 2)))
                for t in texts
            ]

    class _FakeStdio:
        def __init__(self, data: bytes) -> None:
            self.buffer = io.BytesIO(data)

    # 1. Load failure emits ready=false and returns 1.
    out_fail = _FakeStdio(b"")
    monkeypatch.setattr(sys, "stdout", out_fail)
    rc_fail = harrier_main(["--model-dir", "/models"], engine=cast(Any, _FakeEngine(fail_load=True)))
    assert rc_fail == 1
    assert orjson.loads(out_fail.buffer.getvalue()) == {"ready": False, "error": "missing weights ?"}

    # 2. Happy path + protocol errors + graceful shutdown.
    requests_raw = b"".join(
        [
            b"\n",
            b"{not-json\n",
            b"[]\n",
            orjson.dumps({"id": "bad-op", "op": "nope"}) + b"\n",
            orjson.dumps({"id": "bad-texts", "op": "embed", "texts": "oops"}) + b"\n",
            orjson.dumps({"id": "bad-q", "op": "embed", "texts": ["ok"], "is_query": "yes"}) + b"\n",
            orjson.dumps({"id": "boom", "op": "embed", "texts": ["boom"]}) + b"\n",
            orjson.dumps({"id": "ok-1", "op": "embed", "texts": ["hello"], "is_query": True}) + b"\n",
            orjson.dumps({"id": "shutdown", "op": "shutdown"}) + b"\n",
        ]
    )
    out_ok = _FakeStdio(b"")
    monkeypatch.setattr(sys, "stdin", _FakeStdio(requests_raw))
    monkeypatch.setattr(sys, "stdout", out_ok)
    rc_ok = harrier_main(["--model-dir", "/models", "--variant", "quantized"], engine=cast(Any, _FakeEngine()))
    assert rc_ok == 0

    lines = [orjson.loads(line) for line in out_ok.buffer.getvalue().splitlines() if line.strip()]
    assert lines[0] == {"ready": True, "model_id": HARRIER_MODEL_ID, "embedding_dim": HARRIER_EMBEDDING_DIM}
    assert "Invalid JSON" in lines[1]["error"]
    assert "JSON object" in lines[2]["error"]
    assert "Unsupported worker op" in lines[3]["error"]
    assert "'texts' must be a list" in lines[4]["error"]
    assert "'is_query' must be a boolean" in lines[5]["error"]
    assert lines[6] == {"id": "boom", "error": "ort crash"}
    assert lines[7]["id"] == "ok-1"
    assert lines[7]["model_id"] == HARRIER_MODEL_ID
    assert lines[7]["embedding_dim"] == HARRIER_EMBEDDING_DIM
    vals = struct.unpack(f"<{HARRIER_EMBEDDING_DIM}f", base64.b64decode(lines[7]["embeddings_b64"][0]))
    assert vals[:4] == pytest.approx((1.0, 5.0, 0.0, 0.0))
    assert lines[8] == {"id": "shutdown", "ok": True}

    help_proc = subprocess.run(
        [sys.executable, "-m", "svc_embed.services.harrier", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0, help_proc.stderr
    assert "--model-dir" in help_proc.stdout
    assert "--variant" in help_proc.stdout
    assert "--intra-op-threads" in help_proc.stdout


def test_cgroup_cpu_quota_thread_budget_and_empty_token_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify H5 cgroup v2/v1 CPU quota + thread resolution, L-EMB-1 empty-token guard, and L-EMB-4 little-endian/timeout."""
    # 1. Cgroup v2 cpu.max bounded by os.cpu_count().
    cg_v2 = tmp_path / "cpu.max"
    cg_v1_q = tmp_path / "cpu.cfs_quota_us"
    cg_v1_p = tmp_path / "cpu.cfs_period_us"

    cg_v2.write_text("400000 100000\n", encoding="utf-8")
    monkeypatch.setattr(harrier_mod.os, "cpu_count", lambda: 16)
    assert detect_available_cpus(cgroup_v2_path=cg_v2, cgroup_v1_quota_path=cg_v1_q, cgroup_v1_period_path=cg_v1_p) == 4
    assert (
        resolve_onnx_intra_op_threads(
            num_workers=2,
            env={},
            cgroup_v2_path=cg_v2,
            cgroup_v1_quota_path=cg_v1_q,
            cgroup_v1_period_path=cg_v1_p,
        )
        == 2
    )
    assert (
        resolve_onnx_intra_op_threads(
            num_workers=8,
            env={},
            cgroup_v2_path=cg_v2,
            cgroup_v1_quota_path=cg_v1_q,
            cgroup_v1_period_path=cg_v1_p,
        )
        == 1
    )

    # Cgroup v2 quota larger than host cpu_count is clamped by os.cpu_count().
    cg_v2.write_text("3200000 100000\n", encoding="utf-8")
    monkeypatch.setattr(harrier_mod.os, "cpu_count", lambda: 6)
    assert detect_available_cpus(cgroup_v2_path=cg_v2, cgroup_v1_quota_path=cg_v1_q, cgroup_v1_period_path=cg_v1_p) == 6

    # Cgroup v2 fractional < 1 CPU clamps to 1.
    cg_v2.write_text("50000 100000\n", encoding="utf-8")
    assert detect_available_cpus(cgroup_v2_path=cg_v2, cgroup_v1_quota_path=cg_v1_q, cgroup_v1_period_path=cg_v1_p) == 1

    # Cgroup v2 "max" falls back to cgroup v1 quota/period.
    cg_v2.write_text("max 100000\n", encoding="utf-8")
    cg_v1_q.write_text("200000\n", encoding="utf-8")
    cg_v1_p.write_text("100000\n", encoding="utf-8")
    monkeypatch.setattr(harrier_mod.os, "cpu_count", lambda: 16)
    assert detect_available_cpus(cgroup_v2_path=cg_v2, cgroup_v1_quota_path=cg_v1_q, cgroup_v1_period_path=cg_v1_p) == 2

    # Cgroup v1 unlimited (-1) falls back to os.cpu_count().
    cg_v1_q.write_text("-1\n", encoding="utf-8")
    assert (
        detect_available_cpus(
            cgroup_v2_path=tmp_path / "missing-v2",
            cgroup_v1_quota_path=cg_v1_q,
            cgroup_v1_period_path=cg_v1_p,
        )
        == 16
    )

    # Explicit EMBED_ONNX_INTRA_OP_THREADS and explicit arg override cgroup calculation.
    assert resolve_onnx_intra_op_threads(explicit_threads=5, num_workers=2, env={}) == 5
    assert resolve_onnx_intra_op_threads(env={"EMBED_ONNX_INTRA_OP_THREADS": "7"}, num_workers=2) == 7
    assert (
        resolve_onnx_intra_op_threads(
            env={"EMBED_WORKERS": "4"},
            cgroup_v2_path=cg_v2,
            cgroup_v1_quota_path=cg_v1_q,
            cgroup_v1_period_path=cg_v1_p,
        )
        == 4
    )
    with pytest.raises(ValueError, match="EMBED_ONNX_INTRA_OP_THREADS"):
        resolve_onnx_intra_op_threads(env={"EMBED_ONNX_INTRA_OP_THREADS": "0"})
    with pytest.raises(ValueError, match="EMBED_ONNX_INTRA_OP_THREADS"):
        resolve_onnx_intra_op_threads(env={"EMBED_ONNX_INTRA_OP_THREADS": "bad"})
    with pytest.raises(ValueError, match="intra_op_threads"):
        HarrierEmbeddingEngine(tmp_path, intra_op_threads=0)
    with pytest.raises(ValueError, match="intra_op_threads"):
        HarrierEmbeddingEngine(tmp_path, intra_op_threads=True)  # type: ignore[arg-type]

    # 2. L-EMB-1: Defensive empty-token guard prevents [B, 0] tensor crash and all-zero attention mask!
    captured_feeds: list[dict[str, np.ndarray]] = []

    class _CapturingSession:
        def run(self, _outputs: list[str], feeds: dict[str, np.ndarray]) -> tuple[np.ndarray]:
            captured_feeds.append(feeds)
            batch = feeds["input_ids"].shape[0]
            arr = np.tile(np.array([[3.0, 4.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 2)], dtype=np.float32), (batch, 1))
            return (arr,)

    class _EmptyTokenizer:
        def encode_batch(self, texts: list[str]) -> list[SimpleNamespace]:
            if all(t == "" for t in texts):
                return [SimpleNamespace(ids=[], attention_mask=[]) for _ in texts]
            return [
                SimpleNamespace(ids=[HARRIER_PAD_TOKEN_ID, HARRIER_PAD_TOKEN_ID], attention_mask=[0, 0])
                if t == ""
                else SimpleNamespace(ids=[10, 20], attention_mask=[1, 1])
                for t in texts
            ]

    eng = HarrierEmbeddingEngine(tmp_path)
    eng._tokenizer = _EmptyTokenizer()
    eng._session = _CapturingSession()

    # All-empty batch -> [1, 1] pad token with attention_mask=[[1]].
    empty_blobs = eng.encode_texts([""], is_query=False)
    assert len(empty_blobs) == 1
    assert captured_feeds[-1]["input_ids"].tolist() == [[HARRIER_PAD_TOKEN_ID]]
    assert captured_feeds[-1]["attention_mask"].tolist() == [[1]]
    assert struct.unpack(f"<{HARRIER_EMBEDDING_DIM}f", empty_blobs[0])[:2] == pytest.approx((0.6, 0.8))

    # Mixed batch with empty string padded to all-zero mask -> mask[0, 0] forced to 1 so ReduceSum >= 1.
    mixed_blobs = eng.encode_texts(["", "hello"], is_query=False)
    assert len(mixed_blobs) == 2
    assert captured_feeds[-1]["attention_mask"].tolist() == [[1, 0], [1, 1]]

    # 3. L-EMB-4: Verify download_harrier_artifacts does not clamp sub-second timeout_seconds up to 1.0.
    captured_timeout: dict[str, Any] = {}

    class _CaptureClient:
        def __init__(self, *, follow_redirects: bool, timeout: httpx.Timeout) -> None:
            captured_timeout["follow_redirects"] = follow_redirects
            captured_timeout["read"] = timeout.read

        def stream(self, *_args: Any, **_kwargs: Any) -> Any:
            raise httpx.ConnectError("simulated")

        def close(self) -> None:
            pass

    monkeypatch.setattr(harrier_mod.httpx, "Client", _CaptureClient)
    with pytest.raises(HarrierArtifactError, match="simulated"):
        download_harrier_artifacts(
            tmp_path / "dl-subsec",
            base_url="https://mirror.example/harrier",
            timeout_seconds=0.5,
        )
    assert captured_timeout["follow_redirects"] is False
    assert captured_timeout["read"] == pytest.approx(0.5)
