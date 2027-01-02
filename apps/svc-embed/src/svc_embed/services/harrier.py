"""Direct Harrier-OSS-v1-0.6B ONNX engine, artifact downloader, and persistent stdio worker (CMP-EMBED-POOL).

Matches ``mchawa/eidos`` ``EMBEDDING_SCHEMA_VERSION=1`` byte-for-byte with zero ``eidos-ai`` dependency:
- Pinned ``HARRIER_MODEL_ID``, ``HARRIER_HF_REVISION``, and ``HARRIER_ARTIFACT_MANIFEST`` (SHA-256 + size).
- Canonical ``sts_query`` instruction prefix for queries (``is_query=True``).
- Right-padding (``pad_id=151643``, ``<|endoftext|>``) and ``4096``-token truncation (``tokenizers`` 0.x & 1.x).
- Dead GroupQueryAttention dummy KV-cache output pruning before ONNX Runtime session creation.
- L2-normalized little-endian ``float32`` embedding vectors.
- Redirect-safe HTTPS artifact downloader over ``httpx`` (zero ``huggingface-hub`` direct dependency).
- Persistent stdio JSON-lines worker entrypoint (``python -m svc_embed.services.harrier``).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import importlib
import logging
import math
import os
import secrets
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
import orjson

_logger = logging.getLogger(__name__)

# Must match mchawa/eidos EMBEDDING_SCHEMA_VERSION="1" (`eidos.core.index.semantic.model`).
HARRIER_MODEL_ID = "onnx-community/harrier-oss-v1-0.6b-ONNX"
HARRIER_HF_REVISION = "e4daffa011e666dcd2ff2a3c6c05084090ac314d"
HARRIER_HF_BASE_URL = f"https://huggingface.co/{HARRIER_MODEL_ID}/resolve/{HARRIER_HF_REVISION}"
HARRIER_EMBEDDING_DIM = 1024
HARRIER_PAD_TOKEN_ID = 151643
HARRIER_PAD_TOKEN = "<|endoftext|>"
HARRIER_DOC_MAX_LENGTH = 4096
HARRIER_STS_INSTRUCTION = "Instruct: Retrieve semantically similar text\nQuery: "

METADATA_FILES: tuple[str, ...] = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
)

VARIANT_FILES: dict[str, tuple[str, ...]] = {
    "quantized": ("onnx/model_quantized.onnx", "onnx/model_quantized.onnx_data"),
    "fp32": ("onnx/model.onnx", "onnx/model.onnx_data", "onnx/model.onnx_data_1"),
    "fp16": ("onnx/model_fp16.onnx", "onnx/model_fp16.onnx_data"),
}

# Immutable artifact manifest (size_bytes, sha256) pinned to HARRIER_HF_REVISION.
HARRIER_ARTIFACT_MANIFEST: dict[str, tuple[int, str]] = {
    "config.json": (1530, "c55e075ac57223f7442ef1755051e9bd212e0d4ff2ed68694037f5a21dba7eeb"),
    "tokenizer.json": (9117473, "2320ebaed2032c36f5c539cb8531d0642a10024e164f1d81ebbe163b259e3ba5"),
    "tokenizer_config.json": (4650, "e1c8a5341a350885510d652a3a303beabf3a76ef745af6c6b4c3f0d815ccfb5c"),
    "onnx/model_quantized.onnx": (393942, "3c7c03247bf681338ea079ca3875fa48d6b339bacd3abb6b7ce81afa5a357861"),
    "onnx/model_quantized.onnx_data": (706117632, "95e9e447398ba3ef59d54888c820ee8c1b80e4373c56cc5d09b2358ee25d893c"),
    "onnx/model.onnx": (299981, "46e6d18455f25b2ebe9bccdc0fe3bf2a36442796ecc0991141c12c1f098f27b9"),
    "onnx/model.onnx_data": (2094723072, "1f936ece1604ac0117e808f9db9959e3e8b6b860d44d1a6ecf55a5353ee2d55c"),
    "onnx/model.onnx_data_1": (306225152, "5b2a43d2df8ba4706d44769c023f2627309a8e48ec0fea70e92afc1a974e169f"),
    "onnx/model_fp16.onnx": (286948, "460cf6e8d8da587e60976b1e36bb5e433c79e5af9681dbab48abad9353d4957c"),
    "onnx/model_fp16.onnx_data": (1200474112, "b6e76ada3c256d01a39f5896d3cb96d78fcdf566927da0d9445cc9c999e96069"),
}

_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
_MAX_REDIRECTS = 5
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_DEFAULT_CGROUP_V2_CPU_MAX_PATH = Path("/sys/fs/cgroup/cpu.max")
_DEFAULT_CGROUP_V1_QUOTA_PATH = Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
_DEFAULT_CGROUP_V1_PERIOD_PATH = Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us")


def _read_cgroup_cpu_quota(
    *,
    cgroup_v2_path: Path = _DEFAULT_CGROUP_V2_CPU_MAX_PATH,
    cgroup_v1_quota_path: Path = _DEFAULT_CGROUP_V1_QUOTA_PATH,
    cgroup_v1_period_path: Path = _DEFAULT_CGROUP_V1_PERIOD_PATH,
) -> int | None:
    """Read container CPU quota from cgroup v2 ``cpu.max`` or cgroup v1 CFS quota/period."""
    try:
        raw_v2 = cgroup_v2_path.read_text(encoding="utf-8").strip()
    except OSError:
        raw_v2 = ""
    if raw_v2:
        parts = raw_v2.split()
        if len(parts) >= 2 and parts[0] != "max":
            try:
                quota = int(parts[0])
                period = int(parts[1])
            except ValueError:
                quota = 0
                period = 0
            if quota > 0 and period > 0:
                return max(1, quota // period)

    try:
        raw_quota = cgroup_v1_quota_path.read_text(encoding="utf-8").strip()
        raw_period = cgroup_v1_period_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    try:
        quota_us = int(raw_quota)
        period_us = int(raw_period)
    except ValueError:
        return None
    if quota_us > 0 and period_us > 0:
        return max(1, quota_us // period_us)
    return None


def detect_available_cpus(
    *,
    cgroup_v2_path: Path = _DEFAULT_CGROUP_V2_CPU_MAX_PATH,
    cgroup_v1_quota_path: Path = _DEFAULT_CGROUP_V1_QUOTA_PATH,
    cgroup_v1_period_path: Path = _DEFAULT_CGROUP_V1_PERIOD_PATH,
) -> int:
    """Return effective container CPU count bounded by ``os.cpu_count()`` and cgroup v2/v1 quotas."""
    host_cpus = max(1, os.cpu_count() or 1)
    quota_cpus = _read_cgroup_cpu_quota(
        cgroup_v2_path=cgroup_v2_path,
        cgroup_v1_quota_path=cgroup_v1_quota_path,
        cgroup_v1_period_path=cgroup_v1_period_path,
    )
    if quota_cpus is not None:
        return max(1, min(host_cpus, quota_cpus))
    return host_cpus


def resolve_onnx_intra_op_threads(
    *,
    explicit_threads: int | None = None,
    num_workers: int | None = None,
    env: Mapping[str, str] | None = None,
    cgroup_v2_path: Path = _DEFAULT_CGROUP_V2_CPU_MAX_PATH,
    cgroup_v1_quota_path: Path = _DEFAULT_CGROUP_V1_QUOTA_PATH,
    cgroup_v1_period_path: Path = _DEFAULT_CGROUP_V1_PERIOD_PATH,
) -> int:
    """Compute per-worker ONNX/BLAS intra-op thread cap from explicit override or cgroup CPUs / workers."""
    if explicit_threads is not None:
        if isinstance(explicit_threads, bool) or explicit_threads < 1:
            raise ValueError("intra_op_threads must be a positive integer >= 1.")
        return int(explicit_threads)

    source = os.environ if env is None else env
    raw_explicit = source.get("EMBED_ONNX_INTRA_OP_THREADS", "").strip()
    if raw_explicit:
        try:
            parsed = int(raw_explicit)
        except ValueError as exc:
            raise ValueError(
                f"Environment variable 'EMBED_ONNX_INTRA_OP_THREADS' must be an integer, got {raw_explicit!r}."
            ) from exc
        if parsed < 1:
            raise ValueError(f"Environment variable 'EMBED_ONNX_INTRA_OP_THREADS' must be >= 1, got {parsed}.")
        return parsed

    if num_workers is not None:
        if isinstance(num_workers, bool) or num_workers < 1:
            raise ValueError("num_workers must be >= 1.")
        workers = int(num_workers)
    else:
        raw_workers = source.get("EMBED_WORKERS", "").strip()
        workers = 2
        if raw_workers:
            with contextlib.suppress(ValueError):
                parsed_workers = int(raw_workers)
                if parsed_workers >= 1:
                    workers = parsed_workers

    available_cpus = detect_available_cpus(
        cgroup_v2_path=cgroup_v2_path,
        cgroup_v1_quota_path=cgroup_v1_quota_path,
        cgroup_v1_period_path=cgroup_v1_period_path,
    )
    return max(1, available_cpus // workers)


class HarrierArtifactError(RuntimeError):
    """Raised when downloading, validating, or resolving Harrier ONNX artifacts fails."""


def format_harrier_query(query: str) -> str:
    """Format a query string with Harrier's canonical ``sts_query`` instruction prefix."""
    clean = (query or "").strip()
    if clean.startswith("Instruct:"):
        return clean
    return f"{HARRIER_STS_INSTRUCTION}{clean}"


def _read_varint(buf: bytes, pos: int, end: int) -> tuple[int, int]:
    """Read a base-128 protobuf varint from ``buf[pos:end]`` with overflow and bounds checks."""
    val = 0
    shift = 0
    while True:
        if pos >= end:
            raise ValueError("Truncated protobuf varint")
        if shift >= 64:
            raise ValueError("Protobuf varint exceeds 64 bits")
        b = buf[pos]
        if shift == 63 and (b & 0xFE):
            raise ValueError("Protobuf varint exceeds uint64 range")
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _encode_varint(val: int) -> bytes:
    """Encode a non-negative integer as a base-128 protobuf varint."""
    out = bytearray()
    while val > 0x7F:
        out.append((val & 0x7F) | 0x80)
        val >>= 7
    out.append(val & 0x7F)
    return bytes(out)


def _strip_unused_gqa_outputs(onnx_bytes: bytes) -> bytes:
    """Replace unconsumed GroupQueryAttention ``present_k_dummy`` / ``present_v_dummy`` output names with ``""``.

    Prevents ONNX Runtime's ``AllocationPlanner`` from retaining 56 unconsumed ``[B, 8, S, 128]`` float32
    KV-cache tensors across all 28 layers of ``harrier-oss-v1-0.6b-ONNX``.
    """
    if b"present_k_dummy" not in onnx_bytes and b"present_v_dummy" not in onnx_bytes:
        return onnx_bytes

    def _skip_field(buf: bytes, pos: int, end: int, wire_type: int) -> int:
        if wire_type == 0:
            _, pos = _read_varint(buf, pos, end)
            return pos
        if wire_type == 1:
            if pos + 8 > end:
                raise ValueError("Truncated protobuf 64-bit field")
            return pos + 8
        if wire_type == 2:
            length, pos = _read_varint(buf, pos, end)
            if pos + length > end:
                raise ValueError("Truncated protobuf length-delimited field")
            return pos + length
        if wire_type == 5:
            if pos + 4 > end:
                raise ValueError("Truncated protobuf 32-bit field")
            return pos + 4
        raise ValueError(f"Unsupported protobuf wire_type={wire_type}")

    def _rewrite_node(node_buf: bytes) -> bytes:
        if b"present_k_dummy" not in node_buf and b"present_v_dummy" not in node_buf:
            return node_buf
        pos = 0
        end = len(node_buf)
        out = bytearray()
        while pos < end:
            tag_start = pos
            tag, pos = _read_varint(node_buf, pos, end)
            field_num = tag >> 3
            wire_type = tag & 0x07
            if field_num == 2 and wire_type == 2:
                length, val_start = _read_varint(node_buf, pos, end)
                val_end = val_start + length
                if val_end > end:
                    raise ValueError("Truncated protobuf node output field")
                val = node_buf[val_start:val_end]
                if val.endswith((b"/present_k_dummy", b"/present_v_dummy")):
                    out.extend(_encode_varint(tag))
                    out.extend(_encode_varint(0))
                else:
                    out.extend(node_buf[tag_start:val_end])
                pos = val_end
            else:
                pos = _skip_field(node_buf, pos, end, wire_type)
                out.extend(node_buf[tag_start:pos])
        return bytes(out)

    def _rewrite_graph(graph_buf: bytes) -> bytes:
        pos = 0
        end = len(graph_buf)
        out = bytearray()
        while pos < end:
            tag_start = pos
            tag, pos = _read_varint(graph_buf, pos, end)
            field_num = tag >> 3
            wire_type = tag & 0x07
            if field_num == 1 and wire_type == 2:
                length, val_start = _read_varint(graph_buf, pos, end)
                val_end = val_start + length
                if val_end > end:
                    raise ValueError("Truncated protobuf graph node field")
                new_node = _rewrite_node(graph_buf[val_start:val_end])
                out.extend(_encode_varint(tag))
                out.extend(_encode_varint(len(new_node)))
                out.extend(new_node)
                pos = val_end
            else:
                pos = _skip_field(graph_buf, pos, end, wire_type)
                out.extend(graph_buf[tag_start:pos])
        return bytes(out)

    pos = 0
    end = len(onnx_bytes)
    out = bytearray()
    while pos < end:
        tag_start = pos
        tag, pos = _read_varint(onnx_bytes, pos, end)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if field_num == 7 and wire_type == 2:
            length, val_start = _read_varint(onnx_bytes, pos, end)
            val_end = val_start + length
            if val_end > end:
                raise ValueError("Truncated protobuf model graph field")
            new_graph = _rewrite_graph(onnx_bytes[val_start:val_end])
            out.extend(_encode_varint(tag))
            out.extend(_encode_varint(len(new_graph)))
            out.extend(new_graph)
            pos = val_end
        else:
            pos = _skip_field(onnx_bytes, pos, end, wire_type)
            out.extend(onnx_bytes[tag_start:pos])
    return bytes(out)


def _ensure_pruned_onnx_graph(onnx_path: Path) -> Path:
    """Write a sibling ``*.pruned.onnx`` header beside ``onnx_path`` with dead GQA dummy outputs stripped.

    Keeping the pruned header inside ``onnx_path.parent`` lets ONNX Runtime resolve external ``*_data``
    weights relative to the model directory; falls back cleanly to ``onnx_path`` if the directory is read-only.
    """
    resolved = Path(onnx_path).resolve()
    if resolved.name.endswith(".pruned.onnx"):
        return resolved
    pruned_path = resolved.with_name(f"{resolved.stem}.pruned.onnx")
    try:
        if pruned_path.is_symlink():
            raise OSError(f"Refusing to follow symlinked pruned ONNX graph: '{pruned_path}'")
        src_stat = resolved.stat()
        if pruned_path.is_file():
            pruned_stat = pruned_path.stat()
            if pruned_stat.st_size > 0 and pruned_stat.st_mtime >= src_stat.st_mtime:
                return pruned_path
        raw_bytes = resolved.read_bytes()
        pruned_bytes = _strip_unused_gqa_outputs(raw_bytes)
        if pruned_bytes == raw_bytes:
            return resolved
        tmp_path = pruned_path.with_name(f".{pruned_path.stem}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            tmp_path.write_bytes(pruned_bytes)
            os.replace(tmp_path, pruned_path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise
        return pruned_path
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        _logger.warning("Failed to write pruned ONNX graph for %s; falling back to original: %s", resolved.name, exc)
        return resolved


def _safe_regular_file(model_root: Path, rel_path: str) -> Path | None:
    """Return resolved regular file strictly inside ``model_root``, rejecting symlinks and escapes."""
    candidate = model_root
    for segment in rel_path.split("/"):
        candidate = candidate / segment
        if candidate.is_symlink():
            return None
    try:
        if not candidate.is_file() or candidate.stat().st_size <= 0:
            return None
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_relative_to(model_root):
        return None
    return resolved


def detect_installed_variant(model_dir: Path, *, preferred_variant: str | None = None) -> str | None:
    """Return the first complete ONNX graph relative path found inside ``model_dir``."""
    try:
        model_root = Path(model_dir).resolve(strict=True)
    except OSError:
        return None
    if not model_root.is_dir():
        return None

    order: list[str] = []
    norm_pref = (preferred_variant or "").strip().lower()
    if norm_pref in VARIANT_FILES:
        order.append(norm_pref)
    for key in ("quantized", "fp32", "fp16"):
        if key not in order:
            order.append(key)

    for variant_key in order:
        req_files = VARIANT_FILES[variant_key]
        if all(_safe_regular_file(model_root, rel) is not None for rel in req_files):
            return req_files[0]
    return None


class HarrierEmbeddingEngine:
    """Direct ONNX Runtime wrapper for ``onnx-community/harrier-oss-v1-0.6b-ONNX`` (zero ``eidos-ai`` dependency)."""

    def __init__(
        self,
        model_dir: Path,
        *,
        variant: str | None = None,
        onnx_rel_path: str | None = None,
        intra_op_threads: int | None = None,
    ) -> None:
        if intra_op_threads is not None and (isinstance(intra_op_threads, bool) or intra_op_threads < 1):
            raise ValueError("intra_op_threads must be a positive integer >= 1.")
        self.model_dir = Path(model_dir).resolve()
        self.variant = variant.strip().lower() if isinstance(variant, str) and variant.strip() else None
        self.onnx_rel_path = onnx_rel_path
        self.intra_op_threads = int(intra_op_threads) if intra_op_threads is not None else None
        self._tokenizer: Any = None
        self._session: Any = None

    def _ensure_loaded(self) -> None:
        if self._tokenizer is not None and self._session is not None:
            return
        if not self.model_dir.is_dir():
            raise FileNotFoundError(f"Harrier ONNX model directory does not exist: '{self.model_dir}'.")

        tok_path = _safe_regular_file(self.model_dir, "tokenizer.json")
        if tok_path is None:
            raise FileNotFoundError(
                f"Harrier tokenizer file 'tokenizer.json' missing or unsafe under '{self.model_dir}'."
            )

        selected_rel = self.onnx_rel_path or detect_installed_variant(self.model_dir, preferred_variant=self.variant)
        if selected_rel is None:
            raise FileNotFoundError(f"Harrier ONNX artifacts missing or incomplete under '{self.model_dir}'.")
        onnx_path = _safe_regular_file(self.model_dir, selected_rel)
        if onnx_path is None:
            raise FileNotFoundError(f"Harrier ONNX graph '{selected_rel}' missing or unsafe under '{self.model_dir}'.")
        self.onnx_rel_path = selected_rel

        ort: Any = importlib.import_module("onnxruntime")
        tok_mod: Any = importlib.import_module("tokenizers")

        tokenizer = tok_mod.Tokenizer.from_file(str(tok_path))
        # Harrier's lasttoken_gather indexes ReduceSum(attention_mask) - 1, requiring right-padding.
        if callable(getattr(tokenizer, "enable_padding", None)):
            # tokenizers 0.x API
            tokenizer.enable_padding(
                direction="right",
                pad_id=HARRIER_PAD_TOKEN_ID,
                pad_token=HARRIER_PAD_TOKEN,
            )
            tokenizer.enable_truncation(max_length=HARRIER_DOC_MAX_LENGTH)
        else:
            # tokenizers 1.x API: configure then compile()
            tokenizer.padding = tok_mod.Padding(
                direction="right",
                pad_id=HARRIER_PAD_TOKEN_ID,
                pad_token=HARRIER_PAD_TOKEN,
            )
            tokenizer.truncation = tok_mod.Truncation(max_length=HARRIER_DOC_MAX_LENGTH)
            tokenizer = tokenizer.compile()

        sess_opts = ort.SessionOptions()
        cpu_threads = resolve_onnx_intra_op_threads(explicit_threads=self.intra_op_threads)
        sess_opts.intra_op_num_threads = cpu_threads
        sess_opts.inter_op_num_threads = 1
        sess_opts.enable_cpu_mem_arena = False
        sess_opts.enable_mem_pattern = False
        if onnx_path.name == "model.onnx":
            sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        else:
            sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC

        pruned_onnx_path = _ensure_pruned_onnx_graph(onnx_path)
        self._session = ort.InferenceSession(
            str(pruned_onnx_path),
            sess_options=sess_opts,
            providers=["CPUExecutionProvider"],
        )
        self._tokenizer = tokenizer

    def load(self) -> None:
        """Eagerly load tokenizer and ONNX Runtime inference session."""
        self._ensure_loaded()

    def encode_texts(self, texts: Sequence[str], *, is_query: bool = False) -> list[bytes]:
        """Encode texts into L2-normalized 1,024-dim little-endian float32 BLOBs."""
        if not texts:
            return []
        self._ensure_loaded()
        import numpy as np

        formatted = [format_harrier_query(t) if is_query else t for t in texts]
        encodings = self._tokenizer.encode_batch(formatted)
        id_rows: list[list[int]] = [list(e.ids) for e in encodings]
        mask_rows: list[list[int]] = [list(e.attention_mask) for e in encodings]
        max_len = max((len(row) for row in id_rows), default=0)
        if max_len == 0:
            # Defensive guard for custom tokenizers without post-processors when encoding empty strings:
            # substitute a single attended pad token so ONNX Runtime never receives an empty [B, 0] tensor.
            id_rows = [[HARRIER_PAD_TOKEN_ID] for _ in id_rows]
            mask_rows = [[1] for _ in mask_rows]
        else:
            for idx in range(len(id_rows)):
                if not id_rows[idx]:
                    id_rows[idx] = [HARRIER_PAD_TOKEN_ID] * max_len
                    mask_rows[idx] = [1] + [0] * (max_len - 1)
                elif not any(mask_rows[idx]):
                    # Ensure ReduceSum(attention_mask) >= 1 so lasttoken_gather never indexes -1.
                    mask_rows[idx][0] = 1
        input_ids = np.array(id_rows, dtype=np.int64)
        attention_mask = np.array(mask_rows, dtype=np.int64)

        (sentence_embeddings,) = self._session.run(
            ["sentence_embedding"],
            {"input_ids": input_ids, "attention_mask": attention_mask},
        )
        vecs = np.asarray(sentence_embeddings, dtype=np.float32)
        if vecs.ndim != 2 or vecs.shape != (len(texts), HARRIER_EMBEDDING_DIM):
            raise RuntimeError(
                f"Harrier ONNX returned unexpected embedding shape {vecs.shape}; "
                f"expected ({len(texts)}, {HARRIER_EMBEDDING_DIM})."
            )
        if not bool(np.all(np.isfinite(vecs))):
            raise RuntimeError("Harrier ONNX returned non-finite embedding values.")
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        normalized = np.ascontiguousarray(vecs / np.clip(norms, a_min=1e-12, a_max=None), dtype=np.dtype("<f4"))
        return [normalized[i].tobytes() for i in range(normalized.shape[0])]


def _validate_base_url(raw_url: str) -> str:
    """Validate an HTTP(S) artifact base URL, rejecting control chars, credentials, query, fragment, and bad schemes."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        raise HarrierArtifactError("Artifact base URL must not contain control characters.")
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise HarrierArtifactError("Artifact base URL must be a non-empty HTTP(S) URL without whitespace.")
    if any(ch in cleaned for ch in ("?", "#", ";", "\\")):
        raise HarrierArtifactError(f"Artifact base URL must not contain query, fragment, or backslashes: {raw_url!r}")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise HarrierArtifactError(f"Artifact base URL must use http:// or https:// with a valid host: {raw_url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise HarrierArtifactError("Artifact base URL must not embed credentials.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise HarrierArtifactError(f"Artifact base URL has invalid port: {raw_url!r}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise HarrierArtifactError(f"Artifact base URL port out of range: {port}")
    return cleaned


def _hash_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_DOWNLOAD_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _download_one_file(
    client: httpx.Client,
    url: str,
    dest: Path,
    *,
    rel_path: str,
    expected_entry: tuple[int | None, str] | None,
) -> None:
    """Stream one artifact with redirect scheme/downgrade checks, size validation, SHA-256 check, and atomic replace."""
    if dest.is_symlink():
        raise HarrierArtifactError(f"Refusing to overwrite symlink artifact path: '{dest}'.")
    current_url = url
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_name(f".{dest.name}.{os.getpid()}.{secrets.token_hex(4)}.part")
    exp_size = expected_entry[0] if expected_entry is not None else None
    exp_sha = (expected_entry[1] or "").strip().lower() if expected_entry is not None else ""
    try:
        for redirect_count in range(_MAX_REDIRECTS + 1):
            parsed_cur = urlsplit(current_url)
            orig_scheme = parsed_cur.scheme.lower()
            with client.stream(
                "GET",
                current_url,
                headers={
                    "User-Agent": "eidos-factory-svc-embed",
                    "Accept-Encoding": "identity",
                },
                follow_redirects=False,
            ) as resp:
                if resp.status_code in _REDIRECT_STATUS_CODES:
                    if redirect_count >= _MAX_REDIRECTS:
                        raise HarrierArtifactError(
                            f"Too many redirects ({_MAX_REDIRECTS}) while downloading '{rel_path}'."
                        )
                    location = resp.headers.get("location")
                    if not location:
                        raise HarrierArtifactError(
                            f"Redirect response (HTTP {resp.status_code}) missing Location header for '{rel_path}'."
                        )
                    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() or ch == "\\" for ch in location):
                        raise HarrierArtifactError(
                            f"Blocked redirect with invalid Location header characters for '{rel_path}'."
                        )
                    next_url = urljoin(current_url, location)
                    next_parsed = urlsplit(next_url)
                    next_scheme = next_parsed.scheme.lower()
                    if next_scheme not in ("http", "https") or not next_parsed.hostname:
                        raise HarrierArtifactError(
                            f"Blocked redirect to unsupported URL scheme '{next_scheme}' for '{rel_path}'."
                        )
                    if orig_scheme == "https" and next_scheme == "http":
                        raise HarrierArtifactError(f"Blocked insecure HTTPS-to-HTTP redirect for '{rel_path}'.")
                    if next_parsed.username is not None or next_parsed.password is not None:
                        raise HarrierArtifactError(
                            f"Blocked redirect containing embedded credentials for '{rel_path}'."
                        )
                    current_url = next_url
                    continue

                if resp.status_code != 200:
                    raise HarrierArtifactError(
                        f"Failed to download '{rel_path}' from '{current_url}' (HTTP {resp.status_code})."
                    )

                raw_cl = resp.headers.get("content-length")
                raw_cl_clean = raw_cl.strip() if raw_cl is not None else ""
                content_length = int(raw_cl_clean) if raw_cl_clean.isascii() and raw_cl_clean.isdigit() else None
                content_encoding = (resp.headers.get("content-encoding") or "").strip().lower()
                is_identity_encoding = content_encoding in ("", "identity")
                hasher = hashlib.sha256()
                bytes_read = 0
                with tmp_dest.open("wb") as out_fh:
                    for chunk in resp.iter_bytes(chunk_size=_DOWNLOAD_CHUNK_BYTES):
                        if not chunk:
                            continue
                        bytes_read += len(chunk)
                        if exp_size is not None and bytes_read > exp_size:
                            raise HarrierArtifactError(
                                f"Size mismatch for '{rel_path}': expected {exp_size} bytes, "
                                f"received >{exp_size} bytes."
                            )
                        out_fh.write(chunk)
                        hasher.update(chunk)

                if is_identity_encoding and content_length is not None and bytes_read != content_length:
                    raise HarrierArtifactError(
                        f"Truncated download for '{rel_path}': Content-Length={content_length}, received={bytes_read}."
                    )
                if bytes_read == 0:
                    raise HarrierArtifactError(f"Downloaded empty (0-byte) artifact for '{rel_path}'.")

                if expected_entry is not None:
                    if exp_size is not None and bytes_read != exp_size:
                        raise HarrierArtifactError(
                            f"Size mismatch for '{rel_path}': expected {exp_size} bytes, received {bytes_read} bytes."
                        )
                    actual_sha = hasher.hexdigest()
                    if exp_sha and actual_sha != exp_sha:
                        raise HarrierArtifactError(
                            f"SHA-256 verification failed for '{rel_path}': expected {exp_sha}, got {actual_sha}."
                        )

                os.replace(tmp_dest, dest)
                if rel_path.endswith(".onnx"):
                    with contextlib.suppress(OSError):
                        dest.with_name(f"{dest.stem}.pruned.onnx").unlink(missing_ok=True)
                return
    except httpx.HTTPError as exc:
        raise HarrierArtifactError(f"HTTP error downloading '{rel_path}': {exc}") from exc
    except OSError as exc:
        raise HarrierArtifactError(f"Filesystem error saving '{rel_path}': {exc}") from exc
    finally:
        with contextlib.suppress(OSError):
            tmp_dest.unlink(missing_ok=True)


def download_harrier_artifacts(
    target_dir: Path,
    *,
    variant: str = "quantized",
    force: bool = False,
    base_url: str | None = None,
    expected_manifest: Mapping[str, tuple[int | None, str]] | None = None,
    timeout_seconds: float = 1800.0,
    http_client: httpx.Client | None = None,
) -> tuple[Path, str, str | None, frozenset[str]]:
    """Download and SHA-256-verify pinned Harrier ONNX artifacts directly into ``target_dir``.

    Returns ``(resolved_model_dir, model_id, revision, allowed_rel_paths)``.
    """
    norm_variant = variant.strip().lower()
    if norm_variant not in VARIANT_FILES:
        raise ValueError(f"Unsupported Harrier ONNX variant '{variant}'; expected one of {', '.join(VARIANT_FILES)}.")

    resolved_base_url = _validate_base_url(base_url if base_url is not None else HARRIER_HF_BASE_URL)
    manifest: dict[str, tuple[int | None, str]] = (
        dict(expected_manifest) if expected_manifest is not None else dict(HARRIER_ARTIFACT_MANIFEST)
    )
    rel_files = (*METADATA_FILES, *VARIANT_FILES[norm_variant])
    if isinstance(timeout_seconds, bool) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError(f"timeout_seconds must be a finite positive number, got {timeout_seconds!r}.")

    raw_target = Path(target_dir)
    if raw_target.is_symlink():
        raise HarrierArtifactError(f"Refusing to write artifacts into symlink target directory: '{raw_target}'.")
    model_root = raw_target.resolve()
    onnx_dir = model_root / "onnx"
    if onnx_dir.is_symlink():
        raise HarrierArtifactError(f"Refusing to write artifacts into symlink directory: '{onnx_dir}'.")
    onnx_dir.mkdir(parents=True, exist_ok=True)

    owned_client: httpx.Client | None = None
    active_client = http_client
    if active_client is None:
        read_timeout = min(float(timeout_seconds), 300.0)
        owned_client = httpx.Client(
            follow_redirects=False,
            timeout=httpx.Timeout(connect=30.0, read=read_timeout, write=30.0, pool=30.0),
        )
        active_client = owned_client

    try:
        for rel_path in rel_files:
            dest = model_root
            for segment in rel_path.split("/"):
                dest = dest / segment
                if dest.is_symlink():
                    raise HarrierArtifactError(f"Refusing to follow or overwrite symlink artifact path: '{dest}'.")
            expected_entry = manifest.get(rel_path)
            if not force and dest.is_file() and dest.stat().st_size > 0:
                if expected_entry is None:
                    continue
                exp_size, exp_sha = expected_entry
                norm_exp_sha = (exp_sha or "").strip().lower()
                if (exp_size is None or dest.stat().st_size == exp_size) and (
                    not norm_exp_sha or _hash_file_sha256(dest) == norm_exp_sha
                ):
                    continue
            url = f"{resolved_base_url}/{rel_path}"
            _download_one_file(active_client, url, dest, rel_path=rel_path, expected_entry=expected_entry)
    finally:
        if owned_client is not None:
            owned_client.close()

    revision = HARRIER_HF_REVISION if base_url is None else None
    return model_root, HARRIER_MODEL_ID, revision, frozenset(rel_files)


def _safe_error_text(exc: BaseException) -> str:
    return str(exc)[:300].encode("utf-8", errors="replace").decode("utf-8")


def _write_jsonl(payload: Mapping[str, Any]) -> None:
    sys.stdout.buffer.write(orjson.dumps(payload) + b"\n")
    sys.stdout.buffer.flush()


def _parse_worker_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m svc_embed.services.harrier",
        description="Persistent stdio JSON-lines Harrier ONNX embedding worker subprocess.",
    )
    parser.add_argument(
        "--model-dir",
        default=None,
        help="Path to Harrier ONNX model directory (defaults to EIDOS_SEMANTIC_MODEL_DIR or /models).",
    )
    parser.add_argument(
        "--variant",
        default=None,
        help="Preferred ONNX precision variant ('quantized', 'fp32', or 'fp16').",
    )
    parser.add_argument(
        "--intra-op-threads",
        type=int,
        default=None,
        help="Explicit ONNX Runtime intra-op thread count (defaults to EMBED_ONNX_INTRA_OP_THREADS or cgroup quota / workers).",
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    engine: HarrierEmbeddingEngine | None = None,
) -> int:
    """Run the persistent stdio JSON-lines Harrier ONNX embedding worker loop."""
    args = _parse_worker_args(argv)
    model_dir_raw = (
        args.model_dir if args.model_dir is not None else os.environ.get("EIDOS_SEMANTIC_MODEL_DIR", "/models")
    ).strip()
    variant = (
        args.variant if args.variant is not None else os.environ.get("EIDOS_SEMANTIC_VARIANT", "quantized")
    ).strip() or None

    try:
        active_engine = (
            engine
            if engine is not None
            else HarrierEmbeddingEngine(Path(model_dir_raw), variant=variant, intra_op_threads=args.intra_op_threads)
        )
        active_engine.load()
    except Exception as exc:
        _write_jsonl({"ready": False, "error": _safe_error_text(exc)})
        return 1

    _write_jsonl(
        {
            "ready": True,
            "model_id": HARRIER_MODEL_ID,
            "embedding_dim": HARRIER_EMBEDDING_DIM,
        }
    )

    for raw_line in sys.stdin.buffer:
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            req = orjson.loads(stripped)
        except (ValueError, orjson.JSONDecodeError) as exc:
            _write_jsonl({"id": None, "error": f"Invalid JSON request: {exc}"})
            continue
        if not isinstance(req, dict):
            _write_jsonl({"id": None, "error": "Request must be a JSON object."})
            continue

        req_id = req.get("id")
        op = req.get("op", "embed")
        if op == "shutdown":
            _write_jsonl({"id": req_id, "ok": True})
            return 0
        if op != "embed":
            _write_jsonl({"id": req_id, "error": f"Unsupported worker op: {op!r}"})
            continue

        texts = req.get("texts")
        is_query = req.get("is_query", False)
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            _write_jsonl({"id": req_id, "error": "'texts' must be a list of strings."})
            continue
        if not isinstance(is_query, bool):
            _write_jsonl({"id": req_id, "error": "'is_query' must be a boolean."})
            continue

        try:
            blobs = active_engine.encode_texts(texts, is_query=is_query)
            embeddings_b64 = [base64.b64encode(blob).decode("ascii") for blob in blobs]
            _write_jsonl(
                {
                    "id": req_id,
                    "model_id": HARRIER_MODEL_ID,
                    "embedding_dim": HARRIER_EMBEDDING_DIM,
                    "embeddings_b64": embeddings_b64,
                }
            )
        except Exception as exc:
            _write_jsonl({"id": req_id, "error": _safe_error_text(exc)})

    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "HARRIER_ARTIFACT_MANIFEST",
    "HARRIER_DOC_MAX_LENGTH",
    "HARRIER_EMBEDDING_DIM",
    "HARRIER_HF_BASE_URL",
    "HARRIER_HF_REVISION",
    "HARRIER_MODEL_ID",
    "HARRIER_PAD_TOKEN",
    "HARRIER_PAD_TOKEN_ID",
    "HARRIER_STS_INSTRUCTION",
    "METADATA_FILES",
    "VARIANT_FILES",
    "HarrierArtifactError",
    "HarrierEmbeddingEngine",
    "detect_available_cpus",
    "detect_installed_variant",
    "download_harrier_artifacts",
    "format_harrier_query",
    "main",
    "resolve_onnx_intra_op_threads",
]
