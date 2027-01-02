"""Incremental Eidos SQLite snapshot builder, S3/RustFS uploader, and leader-locked orphan GC."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import inspect
import logging
import os
import re
import secrets
import signal
import sqlite3
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import orjson
from compression import zstd

from factory_core.db.types import (
    RepoRecord,
    ServerSettingsRecord,
    SnapshotCreate,
    SnapshotRecord,
)
from factory_core.security import redact_secret
from factory_core.storage import (
    PORTAL_CONTENT_TYPES,
    ObjectNotFoundError,
    SnapshotStore,
    StorageError,
    portal_object_key,
    snapshot_object_key,
    validate_portal_asset_path,
    validate_prefix,
)
from worker_indexer.config.settings import (
    DEFAULT_BUILD_TIMEOUT_SECONDS,
    DEFAULT_PORTAL_BUILD_TIMEOUT_SECONDS,
    MIN_ORPHAN_GC_AGE_SECONDS,
)
from worker_indexer.repositories import WorkerIndexerRepository
from worker_indexer.services.mirror_cache import (
    CheckedOutWorktree,
    IndexerError,
    MirrorCache,
    minimal_subprocess_env,
)

_logger = logging.getLogger(__name__)

_SQLITE_MAGIC = b"SQLite format 3\x00"
_CHUNK_SIZE = 256 * 1024
_SAFE_VER_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
_DB_CACHE_ARTIFACTS: tuple[str, ...] = ("index.db", "index.db-wal", "index.db-shm", "index.db-journal")

# Dedicated negative advisory lock key distinct from POLLER_LEADER_LOCK_KEY (-4540740) & DISCOVERY_LEADER_LOCK_KEY (-4540741).
ORPHAN_GC_LEADER_LOCK_KEY: int = -4540742

DEFAULT_SEMANTIC_TIMEOUT_SECONDS = 300
MAX_PORTAL_FILES = 5000
MAX_PORTAL_FILE_BYTES = 25 * 1024 * 1024
MAX_PORTAL_TOTAL_BYTES = 100 * 1024 * 1024
PORTAL_TRANSFER_CONCURRENCY = 16

SeedOutcome = Literal["hit", "miss", "corrupt"]


def _kill_process_group(pid: int) -> None:
    """Kill an entire subprocess process group cleanly on timeout or cancellation."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, signal.SIGKILL)


async def delete_pruned_snapshot_keys(snapshot_store: SnapshotStore, keys: Sequence[str]) -> list[str]:
    """Delete pruned snapshot object keys and expand trailing-'/' portals/ prefixes safely."""
    sem = asyncio.Semaphore(PORTAL_TRANSFER_CONCURRENCY)
    deleted_keys: list[str] = []

    async def _delete_one(obj_key: str, *, label: str) -> None:
        async with sem:
            try:
                if await snapshot_store.delete_object(obj_key):
                    deleted_keys.append(obj_key)
            except (StorageError, OSError) as exc:
                _logger.warning("Failed to delete pruned %s object '%s': %s", label, obj_key, exc)

    direct_keys: list[str] = []
    portal_keys: list[str] = []
    for key in keys:
        if key.endswith("/"):
            try:
                clean_prefix = validate_prefix(key)
                if not clean_prefix.startswith("portals/"):
                    _logger.warning("Refusing to prune unexpected prefix '%s'", clean_prefix)
                    continue
                objects = await snapshot_store.list_objects(clean_prefix)
            except (StorageError, OSError) as exc:
                _logger.warning("Failed to list pruned portal prefix '%s': %s", key, exc)
                continue
            for obj in objects:
                if obj.key.startswith(clean_prefix):
                    portal_keys.append(obj.key)
            continue
        direct_keys.append(key)

    tasks = [_delete_one(k, label="snapshot") for k in direct_keys] + [
        _delete_one(k, label="portal") for k in portal_keys
    ]
    if tasks:
        await asyncio.gather(*tasks)
    return deleted_keys


class SnapshotBuildError(IndexerError):
    """Raised when Eidos index generation, SQLite backup, compression, or upload fails."""


class LeaseLostError(IndexerError):
    """Raised when a worker detects that its job lease expired or was cancelled before upload/commit."""


@dataclass(frozen=True, slots=True)
class BuildArtifacts:
    """Compressed snapshot artifacts and metadata ready for fenced upload and DB commit."""

    snapshot: SnapshotCreate
    zstd_path: Path
    gzip_path: Path
    is_default_head: bool
    seeded_from_snapshot_id: int | None
    seed_outcome: SeedOutcome
    embedding_warning: str | None
    evicted_mirror_repo_ids: tuple[int, ...] = ()
    portal_files: tuple[tuple[str, Path, str], ...] = ()
    portal_warning: str | None = None
    is_branch_head: bool | None = None


@dataclass(frozen=True, slots=True)
class PublishedSnapshotResult:
    """Outcome of building, uploading, and committing a snapshot."""

    snapshot: SnapshotRecord
    is_default_head: bool
    seeded_from_snapshot_id: int | None
    seed_outcome: SeedOutcome
    embedding_warning: str | None
    evicted_mirror_repo_ids: tuple[int, ...] = ()
    duration_seconds: float = 0.0
    portal_warning: str | None = None
    is_branch_head: bool | None = None


@dataclass(frozen=True, slots=True)
class OrphanGCResult:
    """Summary of one leader-elected orphan snapshot garbage-collection sweep."""

    acquired_lock: bool
    scanned: int = 0
    deleted: int = 0
    skipped_referenced: int = 0
    skipped_recent: int = 0
    errors: int = 0


def _sanitize_version(value: str, *, fallback: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return fallback
    if _SAFE_VER_RE.fullmatch(cleaned) and cleaned not in (".", ".."):
        return cleaned
    sanitized = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip(".")[:64]
    return sanitized or fallback


def _verify_sqlite_quick_check(db_path: Path) -> None:
    """Verify SQLite structural integrity using a read-only URI connection and PRAGMA quick_check."""
    resolved = db_path.resolve(strict=True)
    uri = f"file:{quote(str(resolved), safe='/')}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=30.0)) as conn:
        rows = conn.execute("PRAGMA quick_check;").fetchall()
    if len(rows) != 1 or str(rows[0][0]).strip().lower() != "ok":
        detail = ", ".join(str(r[0]) for r in rows[:5]) if rows else "empty result"
        raise ValueError(f"SQLite PRAGMA quick_check failed: {detail}")


def _validate_and_sanitize_worktree_cache(wt_dir: Path, *, purge_db_files: bool = True) -> Path:
    """Reject symlinks/escapes on eidos/, eidos/.cache/, and index.db{,-wal,-shm,-journal} and optionally purge repo-committed DB files."""
    if wt_dir.is_symlink() or not wt_dir.is_dir():
        raise SnapshotBuildError(f"Worktree directory '{wt_dir}' is missing or a symlink.")
    wt_root = wt_dir.resolve(strict=True)

    eidos_dir = wt_root / "eidos"
    if eidos_dir.is_symlink():
        raise SnapshotBuildError("Refusing symlink at 'eidos' in repository worktree.")
    if eidos_dir.exists():
        if not eidos_dir.is_dir():
            raise SnapshotBuildError("Repository path 'eidos' must be a directory.")
        if not eidos_dir.resolve(strict=True).is_relative_to(wt_root):
            raise SnapshotBuildError("Repository path 'eidos' escapes worktree root.")

    cache_dir = eidos_dir / ".cache"
    if cache_dir.is_symlink():
        raise SnapshotBuildError("Refusing symlink at 'eidos/.cache' in repository worktree.")
    if cache_dir.exists():
        if not cache_dir.is_dir():
            raise SnapshotBuildError("Repository path 'eidos/.cache' must be a directory.")
        if not cache_dir.resolve(strict=True).is_relative_to(wt_root):
            raise SnapshotBuildError("Repository path 'eidos/.cache' escapes worktree root.")

        for name in _DB_CACHE_ARTIFACTS:
            artifact = cache_dir / name
            if artifact.is_symlink():
                raise SnapshotBuildError(f"Refusing symlink at 'eidos/.cache/{name}' in repository worktree.")
            if artifact.exists():
                st = os.lstat(artifact)
                if stat.S_ISLNK(st.st_mode):
                    raise SnapshotBuildError(f"Refusing symlink at 'eidos/.cache/{name}' in repository worktree.")
                if not stat.S_ISREG(st.st_mode):
                    raise SnapshotBuildError(
                        f"Refusing non-regular file at 'eidos/.cache/{name}' in repository worktree."
                    )
                if not artifact.resolve(strict=True).is_relative_to(wt_root):
                    raise SnapshotBuildError(f"Repository path 'eidos/.cache/{name}' escapes worktree root.")
                if purge_db_files:
                    artifact.unlink(missing_ok=True)
    return cache_dir


def _write_seed_atomically(partial_db: Path, wt_dir: Path) -> Path:
    """Safely create eidos/.cache/ (rejecting symlinks/escapes) and atomically install seed via O_NOFOLLOW + os.replace."""
    wt_root = wt_dir.resolve(strict=True)
    cache_dir = _validate_and_sanitize_worktree_cache(wt_root, purge_db_files=True)

    eidos_dir = wt_root / "eidos"
    if not eidos_dir.exists():
        os.mkdir(eidos_dir, 0o755)
    if eidos_dir.is_symlink() or not eidos_dir.is_dir() or not eidos_dir.resolve(strict=True).is_relative_to(wt_root):
        raise SnapshotBuildError("Unsafe 'eidos' directory in repository worktree.")

    if not cache_dir.exists():
        os.mkdir(cache_dir, 0o755)
    if cache_dir.is_symlink() or not cache_dir.is_dir() or not cache_dir.resolve(strict=True).is_relative_to(wt_root):
        raise SnapshotBuildError("Unsafe 'eidos/.cache' directory in repository worktree.")

    target_db = cache_dir / "index.db"
    if target_db.is_symlink():
        raise SnapshotBuildError("Refusing symlink at 'eidos/.cache/index.db' in repository worktree.")

    staging_path = cache_dir / f".seed-{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(staging_path), flags, 0o600)
        with os.fdopen(fd, "wb") as dst_fh, partial_db.open("rb") as src_fh:
            while True:
                chunk = src_fh.read(_CHUNK_SIZE)
                if not chunk:
                    break
                dst_fh.write(chunk)
        if target_db.is_symlink():
            raise SnapshotBuildError("Refusing symlink at 'eidos/.cache/index.db' in repository worktree.")
        os.replace(staging_path, target_db)
        return target_db
    except BaseException:
        with contextlib.suppress(OSError):
            staging_path.unlink(missing_ok=True)
        raise


def _decompress_zstd_to_sqlite(src_zst: Path, dst_db: Path) -> None:
    """Stream-decompress a zstd snapshot and validate its SQLite 3 header and PRAGMA quick_check.

    Explicitly raises ``compression.zstd.ZstdError`` on corrupt zstd frames and
    ``ValueError`` / ``sqlite3.Error`` if the decompressed payload fails header or ``PRAGMA quick_check``.
    """
    header_checked = False
    bytes_written = 0
    with zstd.open(src_zst, "rb") as src_fh, dst_db.open("wb") as dst_fh:
        while True:
            chunk = src_fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            if not header_checked:
                if len(chunk) < len(_SQLITE_MAGIC) or not chunk.startswith(_SQLITE_MAGIC):
                    raise ValueError("Decompressed seed snapshot is not a valid SQLite 3 database.")
                header_checked = True
            dst_fh.write(chunk)
            bytes_written += len(chunk)
    if not header_checked or bytes_written < len(_SQLITE_MAGIC):
        raise ValueError("Decompressed seed snapshot is empty or truncated.")
    _verify_sqlite_quick_check(dst_db)


def _validate_sqlite_source_path(src_db: Path, *, worktree_root: Path | None = None) -> Path:
    """Reject symlinks, non-regular files, and worktree escapes on src_db and its SQLite sidecars."""
    if worktree_root is not None:
        if worktree_root.is_symlink() or not worktree_root.is_dir():
            raise SnapshotBuildError("Worktree root is missing or a symlink.")
        root_resolved = worktree_root.resolve(strict=True)
        try:
            rel = src_db.relative_to(worktree_root)
        except ValueError:
            try:
                rel = src_db.relative_to(root_resolved)
            except ValueError as exc:
                raise SnapshotBuildError(f"Refusing SQLite source '{src_db}' outside worktree root.") from exc
        cur = root_resolved
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                raise SnapshotBuildError(f"Refusing symlink component '{part}' in SQLite source path.")
    else:
        root_resolved = None
        if src_db.is_symlink():
            raise SnapshotBuildError(f"Refusing symlink at SQLite source '{src_db}'.")

    if not src_db.exists():
        raise SnapshotBuildError(f"Expected Eidos index database at '{src_db}' was not created.")
    st = os.lstat(src_db)
    if stat.S_ISLNK(st.st_mode):
        raise SnapshotBuildError(f"Refusing symlink at SQLite source '{src_db}'.")
    if not stat.S_ISREG(st.st_mode):
        raise SnapshotBuildError(f"Expected regular SQLite file at '{src_db}'.")
    resolved_src = src_db.resolve(strict=True)
    if root_resolved is not None and not resolved_src.is_relative_to(root_resolved):
        raise SnapshotBuildError(f"Refusing SQLite source '{src_db}' escaping worktree root.")

    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = src_db.parent / f"{src_db.name}{suffix}"
        if sidecar.is_symlink():
            raise SnapshotBuildError(f"Refusing symlink at SQLite sidecar '{sidecar.name}'.")
        if sidecar.exists():
            sc_st = os.lstat(sidecar)
            if stat.S_ISLNK(sc_st.st_mode) or not stat.S_ISREG(sc_st.st_mode):
                raise SnapshotBuildError(f"Refusing unsafe SQLite sidecar '{sidecar.name}'.")
            if root_resolved is not None and not sidecar.resolve(strict=True).is_relative_to(root_resolved):
                raise SnapshotBuildError(f"Refusing SQLite sidecar '{sidecar.name}' escaping worktree root.")
    return resolved_src


def export_clean_sqlite_backup(
    src_db: Path,
    dst_db: Path,
    *,
    worktree_root: Path | None = None,
) -> tuple[str, str, bool]:
    """Export a clean self-contained SQLite copy via online backup(), verify PRAGMA quick_check, and read metadata."""
    resolved_src = _validate_sqlite_source_path(src_db, worktree_root=worktree_root)
    try:
        with (
            contextlib.closing(sqlite3.connect(str(resolved_src), timeout=30.0)) as src_conn,
            contextlib.closing(sqlite3.connect(str(dst_db), timeout=30.0)) as dst_conn,
        ):
            src_conn.backup(dst_conn)
            dst_conn.execute("PRAGMA journal_mode = DELETE;")
            dst_conn.commit()

            meta_table = dst_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='metadata';"
            ).fetchone()
            rows: dict[str, str] = {}
            if meta_table is not None:
                rows = {str(k): str(v) for k, v in dst_conn.execute("SELECT key, value FROM metadata;").fetchall()}

            raw_schema = str(rows.get("schema_version") or "unknown").strip()
            schema_version = _sanitize_version(raw_schema, fallback="v0")
            raw_emb = str(rows.get("embedding_schema_ver") or rows.get("embedding_schema_version") or "").strip()
            embedding_schema_version = _sanitize_version(raw_emb, fallback="") if raw_emb else ""

            has_embeddings = False
            emb_table = dst_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='spec_embeddings';"
            ).fetchone()
            if emb_table is not None:
                count_row = dst_conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()
                has_embeddings = bool(count_row and int(count_row[0]) > 0)
        _verify_sqlite_quick_check(dst_db)
        return schema_version, embedding_schema_version, has_embeddings
    except (sqlite3.Error, ValueError) as exc:
        raise SnapshotBuildError(f"SQLite backup/metadata inspection failed: {exc}") from exc


def _compress_and_hash_sqlite(
    uncompressed_db: Path,
    *,
    zstd_path: Path,
    gzip_path: Path,
) -> tuple[str, int, str, int, str, int]:
    """Stream-hash uncompressed SQLite DB and emit deterministic .zst and .gz artifacts with wire SHA-256."""
    raw_hasher = hashlib.sha256()
    raw_bytes = 0

    with (
        uncompressed_db.open("rb") as src_fh,
        zstd.open(zstd_path, "wb") as zst_fh,
        gzip_path.open("wb") as gz_raw_fh,
        gzip.GzipFile(filename="", mode="wb", compresslevel=6, fileobj=gz_raw_fh, mtime=0) as gz_fh,
    ):
        while True:
            chunk = src_fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            raw_hasher.update(chunk)
            raw_bytes += len(chunk)
            zst_fh.write(chunk)
            gz_fh.write(chunk)

    zstd_sha, zstd_size = _hash_file(zstd_path)
    gzip_sha, gzip_size = _hash_file(gzip_path)
    return raw_hasher.hexdigest(), raw_bytes, zstd_sha, zstd_size, gzip_sha, gzip_size


def _hash_file(path: Path) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            size += len(chunk)
    return hasher.hexdigest(), size


def _collect_portal_files(
    portal_dir: Path,
    *,
    repo_id: int,
    commit_sha: str,
    build_id: str | None = None,
    repo_slug: str | None = None,
) -> tuple[tuple[str, Path, str], ...]:
    """Validate a built static portal directory, rejecting symlinks, special files, traversal, and oversized bundles.

    Computes a deterministic content-addressed digest ``build_id`` (unless explicitly supplied) so portal rebuilds
    emit immutable ``portals/{repo_segment}/{commit_sha}-{build_id}/...`` keys without overwriting active portals in place.
    Returns ``(object_key, local_path, content_type)`` tuples ordered with non-HTML assets first and ``index.html`` last.
    """
    if portal_dir.is_symlink():
        raise StorageError("Portal output directory must not be a symlink.")
    if not portal_dir.is_dir():
        raise StorageError(f"Portal output directory '{portal_dir}' was not created.")
    portal_root = portal_dir.resolve(strict=True)
    staged_non_index: list[tuple[str, Path, str]] = []
    staged_index: tuple[str, Path, str] | None = None
    total_bytes = 0
    bundle_hasher = hashlib.sha256()

    for raw_dirpath, dirnames, filenames in os.walk(portal_root, topdown=True, followlinks=False):
        dirpath = Path(raw_dirpath)
        dirnames.sort()
        filenames.sort()
        for dirname in dirnames:
            dpath = dirpath / dirname
            if dpath.is_symlink():
                raise StorageError(f"Refusing portal symlink directory: {dirname!r}")
        for filename in filenames:
            fpath = dirpath / filename
            st = os.lstat(fpath)
            if stat.S_ISLNK(st.st_mode):
                raise StorageError(f"Refusing portal symlink file: {filename!r}")
            if not stat.S_ISREG(st.st_mode):
                raise StorageError(f"Refusing non-regular portal file: {filename!r}")
            resolved = fpath.resolve(strict=True)
            if not resolved.is_relative_to(portal_root):
                raise StorageError(f"Refusing portal file escaping output directory: {filename!r}")
            rel_posix = fpath.relative_to(portal_root).as_posix()
            valid_rel = validate_portal_asset_path(rel_posix)
            ext = Path(valid_rel).suffix.lower()
            content_type = PORTAL_CONTENT_TYPES.get(ext)
            if content_type is None:
                _logger.warning("Skipping unsupported portal file extension '%s' (%s)", ext, valid_rel)
                continue
            if st.st_size > MAX_PORTAL_FILE_BYTES:
                raise StorageError(f"Portal file '{valid_rel}' exceeds maximum size ({MAX_PORTAL_FILE_BYTES} bytes).")
            total_bytes += st.st_size
            if total_bytes > MAX_PORTAL_TOTAL_BYTES:
                raise StorageError(f"Portal bundle exceeds maximum total size ({MAX_PORTAL_TOTAL_BYTES} bytes).")
            if len(staged_non_index) + (1 if staged_index is not None else 0) + 1 > MAX_PORTAL_FILES:
                raise StorageError(f"Portal bundle exceeds maximum file count ({MAX_PORTAL_FILES}).")

            bundle_hasher.update(valid_rel.encode("utf-8"))
            bundle_hasher.update(b"\x00")
            file_digest, file_size = _hash_file(resolved)
            bundle_hasher.update(f"{file_size}:{file_digest}\x00".encode("ascii"))

            staged_entry = (valid_rel, resolved, content_type)
            if valid_rel == "index.html":
                staged_index = staged_entry
            else:
                staged_non_index.append(staged_entry)

    if staged_index is None:
        raise StorageError("Portal bundle is missing required index.html entrypoint.")

    effective_build_id = build_id if build_id is not None else bundle_hasher.hexdigest()[:16]
    ordered = [*staged_non_index, staged_index]
    return tuple(
        (
            portal_object_key(
                repo_id=repo_id,
                commit_sha=commit_sha,
                relative_path=valid_rel,
                build_id=effective_build_id,
                repo_slug=repo_slug,
            ),
            resolved_path,
            content_type,
        )
        for valid_rel, resolved_path, content_type in ordered
    )


class IncrementalSnapshotBuilder:
    """Builds incremental Eidos snapshots from bare mirrors, seeds from SnapshotStore, and uploads to RustFS/S3."""

    def __init__(
        self,
        *,
        state_store: WorkerIndexerRepository,
        snapshot_store: SnapshotStore,
        mirror_cache: MirrorCache,
        eidos_binary: str = "eidos",
        embed_service_url: str | None = None,
        embed_internal_token: str | None = None,
        build_timeout_seconds: int = DEFAULT_BUILD_TIMEOUT_SECONDS,
        semantic_timeout_seconds: int = DEFAULT_SEMANTIC_TIMEOUT_SECONDS,
        portal_build_timeout_seconds: int = DEFAULT_PORTAL_BUILD_TIMEOUT_SECONDS,
        host_env: Mapping[str, str] | None = None,
    ) -> None:
        if build_timeout_seconds < 1:
            raise ValueError("build_timeout_seconds must be >= 1.")
        if semantic_timeout_seconds < 1:
            raise ValueError("semantic_timeout_seconds must be >= 1.")
        if portal_build_timeout_seconds < 1:
            raise ValueError("portal_build_timeout_seconds must be >= 1.")

        self.state_store = state_store
        self.snapshot_store = snapshot_store
        self.mirror_cache = mirror_cache
        self.eidos_binary = eidos_binary
        self.embed_service_url = embed_service_url.strip().rstrip("/") if embed_service_url else None
        self.embed_internal_token = embed_internal_token.strip() if embed_internal_token else None
        self.build_timeout_seconds = int(build_timeout_seconds)
        self.semantic_timeout_seconds = int(semantic_timeout_seconds)
        self.portal_build_timeout_seconds = int(portal_build_timeout_seconds)
        self._host_env = host_env
        self._pending_enter_tasks: set[asyncio.Task[object]] = set()
        self._background_cleanup_tasks: set[asyncio.Task[object]] = set()

    async def drain_background_cleanups(self) -> None:
        """Await any in-flight worktree enter tasks and deferred off-loop worktree cleanup tasks."""
        while self._pending_enter_tasks or self._background_cleanup_tasks:
            pending = (*self._pending_enter_tasks, *self._background_cleanup_tasks)
            await asyncio.gather(*pending, return_exceptions=True)

    def _remote_embed_endpoint(self) -> str | None:
        if not self.embed_service_url:
            return None
        if self.embed_service_url.endswith("/v1/embed"):
            return self.embed_service_url
        return f"{self.embed_service_url}/v1/embed"

    async def _run_eidos_cli(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        extra_env: Mapping[str, str] | None = None,
        timeout: int,
    ) -> tuple[int, str, str]:
        """Run eidos CLI with minimal allowlisted env, offline flags, and cancellation-safe cleanup."""
        env_extra: dict[str, str] = {
            "HF_HUB_OFFLINE": "1",
            "EIDOS_NO_UPDATE_CHECK": "1",
        }
        if extra_env:
            env_extra.update(extra_env)
        env = minimal_subprocess_env(host_env=self._host_env, extra=env_extra)

        proc = await asyncio.create_subprocess_exec(
            self.eidos_binary,
            *args,
            cwd=str(cwd),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=float(timeout))
        except BaseException:
            _kill_process_group(proc.pid)
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
            raise

        stdout_text = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_text = stderr_b.decode("utf-8", errors="replace").strip()
        return int(proc.returncode or 0), stdout_text, stderr_text

    async def _seed_from_latest_snapshot(
        self,
        repo: RepoRecord,
        worktree_dir: Path,
        tmp_dir: Path,
        *,
        branch: str | None = None,
    ) -> tuple[int | None, SeedOutcome]:
        """Download and decompress the branch's latest snapshot (falling back to default_branch) into index.db.

        Explicitly catches ``compression.zstd.ZstdError`` (Python 3.14 subclasses Exception directly)
        and fails open to a clean cold build when missing or corrupt.
        """
        await asyncio.to_thread(_validate_and_sanitize_worktree_cache, worktree_dir, purge_db_files=True)
        target_branch = (branch or repo.default_branch).strip() or repo.default_branch
        latest = await self.state_store.get_latest_snapshot(repo.id, branch=target_branch)
        if latest is None and target_branch != repo.default_branch:
            latest = await self.state_store.get_latest_snapshot(repo.id, branch=repo.default_branch)
        if latest is None:
            return None, "miss"

        seed_zst = tmp_dir / "seed.index.db.zst"
        partial_db = tmp_dir / "seed.index.db"
        target_db = worktree_dir / "eidos" / ".cache" / "index.db"
        try:
            await self.snapshot_store.get_object_to_file(latest.zstd_object_key, seed_zst)
            await asyncio.to_thread(_decompress_zstd_to_sqlite, seed_zst, partial_db)
            await asyncio.to_thread(_write_seed_atomically, partial_db, worktree_dir)
            return latest.id, "hit"
        except ObjectNotFoundError as exc:
            _logger.warning(
                "Latest snapshot object '%s' missing for repo %s; falling back to cold build: %s",
                latest.zstd_object_key,
                repo.slug,
                exc,
            )
            if not target_db.is_symlink():
                target_db.unlink(missing_ok=True)
            return None, "miss"
        except (zstd.ZstdError, StorageError, OSError, sqlite3.Error, ValueError) as exc:
            _logger.warning(
                "Failed to decompress/validate seed snapshot '%s' for repo %s; falling back to cold build: %s",
                latest.zstd_object_key,
                repo.slug,
                exc,
            )
            if not target_db.is_symlink():
                target_db.unlink(missing_ok=True)
            return None, "corrupt"
        finally:
            seed_zst.unlink(missing_ok=True)
            partial_db.unlink(missing_ok=True)

    async def _run_optional_remote_semantic_sync(
        self,
        repo: RepoRecord,
        worktree_dir: Path,
        *,
        commit_sha: str,
        enable_embeddings: bool,
    ) -> str | None:
        """Run remote semantic sync against svc-embed when enabled, always failing open to a warning."""
        remote_url = self._remote_embed_endpoint()
        if not enable_embeddings or not remote_url:
            return None
        if not self.embed_internal_token:
            warning = "remote semantic sync skipped: EMBED_INTERNAL_TOKEN is not configured"
            _logger.warning("Semantic sync skipped for %s@%s: %s", repo.slug, commit_sha[:12], warning)
            return warning

        extra_env: dict[str, str] = {
            "EIDOS_SEMANTIC_REMOTE_EMBED_URL": remote_url,
            "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "true",
            "EIDOS_INDEX_REMOTE_TOKEN": self.embed_internal_token,
        }

        try:
            rc, stdout_text, stderr_text = await self._run_eidos_cli(
                ["index", "semantic", "sync", "--json"],
                cwd=worktree_dir,
                extra_env=extra_env,
                timeout=self.semantic_timeout_seconds,
            )
        except (TimeoutError, OSError) as exc:
            detail = redact_secret(str(exc), self.embed_internal_token or "")[:300]
            warning = f"remote semantic sync error: {detail}" if detail else "remote semantic sync timed out"
            _logger.warning("Semantic sync skipped for %s@%s: %s", repo.slug, commit_sha[:12], warning)
            return warning

        if rc != 0:
            raw_detail = stderr_text or stdout_text or f"exit code {rc}"
            warning = redact_secret(raw_detail, self.embed_internal_token or "")[:300]
            _logger.warning("Semantic sync failed open for %s@%s: %s", repo.slug, commit_sha[:12], warning)
            return warning

        if stdout_text:
            with contextlib.suppress(orjson.JSONDecodeError, ValueError):
                parsed = orjson.loads(stdout_text)
                if isinstance(parsed, dict):
                    raw_warn = parsed.get("warning") or parsed.get("error")
                    if isinstance(raw_warn, str) and raw_warn.strip():
                        return redact_secret(raw_warn.strip(), self.embed_internal_token or "")[:300]
        return None

    async def _run_optional_portal_build(
        self,
        repo: RepoRecord,
        worktree_dir: Path,
        portal_out_dir: Path,
        *,
        commit_sha: str,
        portal_enabled: bool,
    ) -> tuple[str | None, tuple[tuple[str, Path, str], ...], str | None]:
        """Build and validate static Eidos Portal bundle fail-open to portal_warning."""
        if not portal_enabled:
            return None, (), None
        eidos_dir = worktree_dir / "eidos"
        if eidos_dir.is_symlink():
            warning = "portal build skipped: eidos/ must not be a symlink"
            _logger.warning("Portal build rejected symlink eidos/ for %s@%s", repo.slug, commit_sha[:12])
            return None, (), warning
        if not eidos_dir.is_dir():
            return None, (), "portal build skipped: eidos/ directory not found"
        try:
            rc, stdout_text, stderr_text = await self._run_eidos_cli(
                ["portal", "build", "-p", "eidos", "-o", str(portal_out_dir), "--no-single-file"],
                cwd=worktree_dir,
                timeout=self.portal_build_timeout_seconds,
            )
        except TimeoutError:
            warning = f"portal build timed out after {self.portal_build_timeout_seconds}s"
            _logger.warning("Portal build timed out for %s@%s", repo.slug, commit_sha[:12])
            return None, (), warning
        except OSError as exc:
            detail = redact_secret(str(exc), self.embed_internal_token or "")[:260]
            warning = f"portal build error: {detail}" if detail else "portal build failed to launch"
            _logger.warning("Portal build failed open for %s@%s: %s", repo.slug, commit_sha[:12], warning)
            return None, (), warning

        if rc != 0:
            raw_detail = stderr_text or stdout_text or f"exit code {rc}"
            detail = redact_secret(raw_detail, self.embed_internal_token or "")[:260]
            warning = f"portal build failed (exit {rc}): {detail}"[:300]
            _logger.warning("Portal build failed open for %s@%s: %s", repo.slug, commit_sha[:12], warning)
            return None, (), warning

        try:
            files = await asyncio.to_thread(
                _collect_portal_files,
                portal_out_dir,
                repo_id=repo.id,
                commit_sha=commit_sha,
                repo_slug=repo.slug,
            )
        except (StorageError, OSError, ValueError) as exc:
            detail = redact_secret(str(exc), self.embed_internal_token or "")[:260]
            warning = f"portal bundle rejected: {detail}"[:300]
            _logger.warning("Portal bundle rejected for %s@%s: %s", repo.slug, commit_sha[:12], warning)
            return None, (), warning

        prefix = files[-1][0].rsplit("/", 1)[0]
        return prefix, files, None

    async def build_artifacts(
        self,
        repo: RepoRecord,
        *,
        export_dir: Path,
        requested_sha: str | None = None,
        branch: str | None = None,
        settings: ServerSettingsRecord | None = None,
        job_id: int | None = None,
    ) -> BuildArtifacts:
        """Sync mirror, check out ephemeral worktree, seed, sync index, optional portal build, backup SQLite, and compress."""
        started = time.monotonic()
        history_depth = repo.history_depth or (settings.default_history_depth if settings is not None else 500)
        enable_embeddings = settings.enable_embeddings if settings is not None else True
        portal_enabled = (
            repo.portal_enabled
            if repo.portal_enabled is not None
            else (settings.portal_enabled if settings is not None else False)
        )

        credential_profile = None
        if repo.credential_profile_id is not None:
            credential_profile = await self.state_store.get_forge_credential(repo.credential_profile_id)
            if credential_profile is None:
                raise SnapshotBuildError(
                    f"Credential profile {repo.credential_profile_id} referenced by repo '{repo.slug}' was not found."
                )
            if credential_profile.forge != repo.forge:
                raise SnapshotBuildError(
                    f"Credential profile {credential_profile.id} forge '{credential_profile.forge}' "
                    f"does not match repo '{repo.slug}' forge '{repo.forge}'."
                )

        def _acquire_and_hold() -> contextlib.AbstractContextManager[object]:
            if job_id is not None and "job_id" in inspect.signature(self.mirror_cache.acquire_worktree).parameters:
                return self.mirror_cache.acquire_worktree(
                    repo,
                    requested_sha=requested_sha,
                    branch=branch,
                    history_depth=history_depth,
                    credential_profile=credential_profile,
                    job_id=job_id,
                )
            return self.mirror_cache.acquire_worktree(
                repo,
                requested_sha=requested_sha,
                branch=branch,
                history_depth=history_depth,
                credential_profile=credential_profile,
            )

        repo_lock = self.mirror_cache.repo_async_lock(repo.id)
        async with repo_lock:
            ctx = _acquire_and_hold()
            enter_task: asyncio.Task[object] = asyncio.create_task(asyncio.to_thread(ctx.__enter__))
            self._pending_enter_tasks.add(enter_task)
            enter_task.add_done_callback(self._pending_enter_tasks.discard)
            try:
                checked_out = await asyncio.shield(enter_task)
            except asyncio.CancelledError:

                def _exit_ctx() -> None:
                    with contextlib.suppress(BaseException):
                        ctx.__exit__(None, None, None)

                def _cleanup_on_cancel(done_task: asyncio.Task[object]) -> None:
                    if done_task.cancelled() or done_task.exception() is not None:
                        return
                    try:
                        bg_task: asyncio.Task[object] = asyncio.create_task(asyncio.to_thread(_exit_ctx))
                    except RuntimeError:
                        _exit_ctx()
                        return
                    self._background_cleanup_tasks.add(bg_task)
                    bg_task.add_done_callback(self._background_cleanup_tasks.discard)

                enter_task.add_done_callback(_cleanup_on_cancel)
                raise
        try:
            assert isinstance(checked_out, CheckedOutWorktree)
            wt_dir = checked_out.worktree_path

            # Validate worktree eidos/.cache paths & purge any repo-committed SQLite/WAL/SHM/journal files before seeding or running eidos.
            await asyncio.to_thread(_validate_and_sanitize_worktree_cache, wt_dir, purge_db_files=True)

            seed_id, seed_outcome = await self._seed_from_latest_snapshot(
                repo,
                wt_dir,
                export_dir,
                branch=checked_out.branch,
            )

            try:
                rc, stdout_text, stderr_text = await self._run_eidos_cli(
                    ["index", "sync", "--no-semantic", "--json"],
                    cwd=wt_dir,
                    timeout=self.build_timeout_seconds,
                )
            except TimeoutError as exc:
                raise SnapshotBuildError(f"eidos index sync timed out after {self.build_timeout_seconds}s.") from exc
            except OSError as exc:
                raise SnapshotBuildError(f"Failed to launch eidos CLI '{self.eidos_binary}': {exc}") from exc

            if rc != 0:
                detail = (stderr_text or stdout_text or f"exit code {rc}")[:400]
                raise SnapshotBuildError(f"eidos index sync failed (exit {rc}): {detail}")

            embedding_warning = await self._run_optional_remote_semantic_sync(
                repo,
                wt_dir,
                commit_sha=checked_out.commit_sha,
                enable_embeddings=enable_embeddings,
            )

            portal_out_dir = export_dir / "portal"
            portal_prefix, portal_files, portal_warning = await self._run_optional_portal_build(
                repo,
                wt_dir,
                portal_out_dir,
                commit_sha=checked_out.commit_sha,
                portal_enabled=portal_enabled,
            )

            src_db = wt_dir / "eidos" / ".cache" / "index.db"
            exported_db = export_dir / "index.db"
            zstd_path = export_dir / "index.db.zst"
            gzip_path = export_dir / "index.db.gz"

            schema_version, embedding_schema_version, has_embeddings = await asyncio.to_thread(
                export_clean_sqlite_backup,
                src_db,
                exported_db,
                worktree_root=wt_dir,
            )
            (
                uncompressed_sha256,
                uncompressed_bytes,
                zstd_sha256,
                zstd_bytes,
                gzip_sha256,
                gzip_bytes,
            ) = await asyncio.to_thread(
                _compress_and_hash_sqlite,
                exported_db,
                zstd_path=zstd_path,
                gzip_path=gzip_path,
            )
            exported_db.unlink(missing_ok=True)
        finally:
            cleanup_task: asyncio.Task[object] = asyncio.create_task(asyncio.to_thread(ctx.__exit__, None, None, None))
            self._background_cleanup_tasks.add(cleanup_task)
            cleanup_task.add_done_callback(self._background_cleanup_tasks.discard)
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                with contextlib.suppress(BaseException):
                    await cleanup_task
                raise

        zstd_key = snapshot_object_key(
            repo_id=repo.id,
            commit_sha=checked_out.commit_sha,
            schema_version=schema_version,
            embedding_schema_version=embedding_schema_version,
            uncompressed_sha256=uncompressed_sha256,
            encoding="zstd",
            repo_slug=repo.slug,
        )
        gzip_key = snapshot_object_key(
            repo_id=repo.id,
            commit_sha=checked_out.commit_sha,
            schema_version=schema_version,
            embedding_schema_version=embedding_schema_version,
            uncompressed_sha256=uncompressed_sha256,
            encoding="gzip",
            repo_slug=repo.slug,
        )

        now_utc = datetime.now(UTC)
        duration_ms = max(0, int((time.monotonic() - started) * 1000))
        snapshot_create = SnapshotCreate(
            repo_id=repo.id,
            commit_sha=checked_out.commit_sha,
            branch=checked_out.branch,
            schema_version=schema_version,
            embedding_schema_version=embedding_schema_version,
            uncompressed_sha256=uncompressed_sha256,
            uncompressed_bytes=uncompressed_bytes,
            zstd_object_key=zstd_key,
            zstd_sha256=zstd_sha256,
            zstd_bytes=zstd_bytes,
            gzip_object_key=gzip_key,
            gzip_sha256=gzip_sha256,
            gzip_bytes=gzip_bytes,
            has_embeddings=has_embeddings,
            embedding_warning=embedding_warning,
            portal_prefix=portal_prefix if portal_files else None,
            portal_built_at=now_utc if portal_files else None,
            portal_warning=portal_warning,
            build_duration_ms=duration_ms,
            built_at=now_utc,
        )
        return BuildArtifacts(
            snapshot=snapshot_create,
            zstd_path=zstd_path,
            gzip_path=gzip_path,
            is_default_head=checked_out.is_default_head,
            seeded_from_snapshot_id=seed_id,
            seed_outcome=seed_outcome,
            embedding_warning=embedding_warning,
            evicted_mirror_repo_ids=checked_out.evicted_repo_ids,
            portal_files=portal_files,
            portal_warning=portal_warning,
            is_branch_head=checked_out.is_branch_head,
        )

    async def upload_artifacts(self, artifacts: BuildArtifacts) -> None:
        """Upload immutable content-addressed .zst and .gz artifacts to SnapshotStore."""
        await self.snapshot_store.put_object_file(
            artifacts.snapshot.zstd_object_key,
            artifacts.zstd_path,
            content_type="application/zstd",
            content_sha256=artifacts.snapshot.zstd_sha256,
        )
        await self.snapshot_store.put_object_file(
            artifacts.snapshot.gzip_object_key,
            artifacts.gzip_path,
            content_type="application/gzip",
            content_sha256=artifacts.snapshot.gzip_sha256,
        )

    async def upload_portal_artifacts(self, artifacts: BuildArtifacts) -> SnapshotCreate:
        """Upload validated portal static assets (non-HTML concurrently, index.html strictly last), failing open."""
        if not artifacts.portal_files:
            return artifacts.snapshot
        non_html_entries = [entry for entry in artifacts.portal_files if not entry[2].lower().startswith("text/html")]
        other_html_entries = [
            entry
            for entry in artifacts.portal_files
            if entry[2].lower().startswith("text/html") and not entry[0].endswith("/index.html")
        ]
        index_entries = [
            entry
            for entry in artifacts.portal_files
            if entry[2].lower().startswith("text/html") and entry[0].endswith("/index.html")
        ]
        sem = asyncio.Semaphore(PORTAL_TRANSFER_CONCURRENCY)

        async def _upload_one(obj_key: str, local_path: Path, content_type: str) -> None:
            async with sem:
                await self.snapshot_store.put_object_file(
                    obj_key,
                    local_path,
                    content_type=content_type,
                )

        upload_warning: str | None = None
        try:
            if non_html_entries:
                async with asyncio.TaskGroup() as tg:
                    for obj_key, local_path, content_type in non_html_entries:
                        tg.create_task(_upload_one(obj_key, local_path, content_type))
            if other_html_entries:
                async with asyncio.TaskGroup() as tg:
                    for obj_key, local_path, content_type in other_html_entries:
                        tg.create_task(_upload_one(obj_key, local_path, content_type))
            for obj_key, local_path, content_type in index_entries:
                await self.snapshot_store.put_object_file(
                    obj_key,
                    local_path,
                    content_type=content_type,
                )
        except* (StorageError, OSError) as exc_group:
            first_exc = exc_group.exceptions[0]
            detail = redact_secret(str(first_exc), self.embed_internal_token or "")[:260]
            upload_warning = f"portal upload failed: {detail}"[:300]
            _logger.warning(
                "Portal upload failed open for repo %s@%s: %s",
                artifacts.snapshot.repo_id,
                artifacts.snapshot.commit_sha[:12],
                upload_warning,
            )

        if upload_warning is not None:
            return replace(
                artifacts.snapshot,
                portal_prefix=None,
                portal_built_at=None,
                portal_warning=upload_warning,
            )
        return artifacts.snapshot

    async def build_and_publish(
        self,
        repo: RepoRecord,
        *,
        requested_sha: str | None = None,
        branch: str | None = None,
        settings: ServerSettingsRecord | None = None,
        pre_upload_fence: Callable[[], Awaitable[bool]] | None = None,
        commit_fn: Callable[[SnapshotCreate, bool], Awaitable[SnapshotRecord | None]] | None = None,
        job_id: int | None = None,
    ) -> PublishedSnapshotResult:
        """Build snapshot artifacts, verify optional lease fence before upload, upload, and commit atomically."""
        started = time.monotonic()
        self.mirror_cache.tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="eidos-snap-export-", dir=self.mirror_cache.tmp_dir) as raw_tmp:
            export_dir = Path(raw_tmp)
            if job_id is not None and "job_id" in inspect.signature(self.build_artifacts).parameters:
                artifacts = await self.build_artifacts(
                    repo,
                    export_dir=export_dir,
                    requested_sha=requested_sha,
                    branch=branch,
                    settings=settings,
                    job_id=job_id,
                )
            else:
                artifacts = await self.build_artifacts(
                    repo,
                    export_dir=export_dir,
                    requested_sha=requested_sha,
                    branch=branch,
                    settings=settings,
                )

            if pre_upload_fence is not None:
                still_valid = await pre_upload_fence()
                if not still_valid:
                    raise LeaseLostError(
                        f"Lease lost before artifact upload for repo {repo.id} ({repo.slug})@{artifacts.snapshot.commit_sha[:12]}."
                    )

            await self.upload_artifacts(artifacts)
            snapshot_to_commit = await self.upload_portal_artifacts(artifacts)

            should_update_latest = (
                artifacts.is_branch_head if artifacts.is_branch_head is not None else artifacts.is_default_head
            )
            if commit_fn is not None:
                committed = await commit_fn(snapshot_to_commit, should_update_latest)
                if committed is None:
                    raise LeaseLostError(
                        f"Lease fenced during atomic snapshot commit for repo {repo.id} ({repo.slug})."
                    )
            else:
                committed = await self.state_store.commit_snapshot(
                    snapshot_to_commit,
                    update_latest=should_update_latest,
                )

            return PublishedSnapshotResult(
                snapshot=committed,
                is_default_head=artifacts.is_default_head,
                seeded_from_snapshot_id=artifacts.seeded_from_snapshot_id,
                seed_outcome=artifacts.seed_outcome,
                embedding_warning=artifacts.embedding_warning,
                evicted_mirror_repo_ids=artifacts.evicted_mirror_repo_ids,
                duration_seconds=max(0.0, time.monotonic() - started),
                portal_warning=snapshot_to_commit.portal_warning,
                is_branch_head=should_update_latest,
            )


def _extract_portal_bundle_prefix(object_key: str) -> str | None:
    """Extract the 3-segment ``portals/{repo_segment}/{sha}[-{build_id}]/`` prefix from a portal object key in O(1)."""
    parts = object_key.split("/", 3)
    if len(parts) < 4 or parts[0] != "portals" or not parts[1] or not parts[2]:
        return None
    return f"{parts[0]}/{parts[1]}/{parts[2]}/"


class OrphanGarbageCollector:
    """Leader-elected periodic garbage collector for unreferenced grace-aged snapshot and portal objects."""

    def __init__(
        self,
        *,
        state_store: WorkerIndexerRepository,
        snapshot_store: SnapshotStore,
        lease_seconds: int = 300,
        orphan_min_age_seconds: int = MIN_ORPHAN_GC_AGE_SECONDS,
        leader_lock_key: int = ORPHAN_GC_LEADER_LOCK_KEY,
        prefix: str = "snapshots/",
        portal_prefix: str = "portals/",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be >= 1.")
        self.state_store = state_store
        self.snapshot_store = snapshot_store
        self.lease_seconds = int(lease_seconds)
        # Hard safety floor: never delete objects younger than max(3600s, 2 * lease_seconds).
        self.effective_min_age_seconds = max(
            int(orphan_min_age_seconds),
            MIN_ORPHAN_GC_AGE_SECONDS,
            2 * self.lease_seconds,
        )
        self.leader_lock_key = int(leader_lock_key)
        self.prefix = prefix
        self.portal_prefix = portal_prefix
        self._clock = clock or (lambda: datetime.now(UTC))

    async def run_once(self) -> OrphanGCResult:
        """Acquire leader lock, find unreferenced snapshots/ and portals/ objects older than min age, and delete them."""
        async with self.state_store.leader_lock(self.leader_lock_key) as acquired:
            if not acquired:
                return OrphanGCResult(acquired_lock=False)

            now = self._clock()
            if now.tzinfo is None:
                now = now.replace(tzinfo=UTC)
            cutoff = now - timedelta(seconds=self.effective_min_age_seconds)

            # List storage objects BEFORE querying DB referenced keys/prefixes so newly committed objects are never misclassified.
            raw_snapshot_objects = await self.snapshot_store.list_objects(self.prefix)
            raw_portal_objects = (
                await self.snapshot_store.list_objects(self.portal_prefix) if self.portal_prefix else []
            )
            snapshot_objects = [
                obj for obj in raw_snapshot_objects if not self.prefix or obj.key.startswith(self.prefix)
            ]
            portal_objects = [
                obj for obj in raw_portal_objects if self.portal_prefix and obj.key.startswith(self.portal_prefix)
            ]
            referenced_keys = await self.state_store.list_all_snapshot_object_keys()
            active_portal_prefixes: set[str] = (
                {f"{p.strip().rstrip('/')}/" for p in await self.state_store.list_all_portal_prefixes() if p.strip()}
                if self.portal_prefix
                else set()
            )

            deleted = 0
            skipped_referenced = 0
            skipped_recent = 0
            errors = 0

            def _is_too_recent(mtime: datetime | None) -> bool:
                if mtime is None:
                    return True
                normalized = mtime.replace(tzinfo=UTC) if mtime.tzinfo is None else mtime.astimezone(UTC)
                return normalized >= cutoff

            to_delete: list[tuple[str, str]] = []
            for obj in snapshot_objects:
                if obj.key in referenced_keys:
                    skipped_referenced += 1
                    continue
                if _is_too_recent(obj.last_modified):
                    skipped_recent += 1
                    continue
                to_delete.append((obj.key, "snapshot"))

            for obj in portal_objects:
                bundle_prefix = _extract_portal_bundle_prefix(obj.key)
                if bundle_prefix is not None and bundle_prefix in active_portal_prefixes:
                    skipped_referenced += 1
                    continue
                if _is_too_recent(obj.last_modified):
                    skipped_recent += 1
                    continue
                to_delete.append((obj.key, "portal"))

            if to_delete:
                sem = asyncio.Semaphore(PORTAL_TRANSFER_CONCURRENCY)

                async def _delete_candidate(obj_key: str, label: str) -> Literal["deleted", "absent", "error"]:
                    async with sem:
                        try:
                            removed = await self.snapshot_store.delete_object(obj_key)
                            return "deleted" if removed else "absent"
                        except (StorageError, OSError) as exc:
                            _logger.warning("Orphan GC failed to delete %s object '%s': %s", label, obj_key, exc)
                            return "error"

                outcomes = await asyncio.gather(*(_delete_candidate(k, lbl) for k, lbl in to_delete))
                for outcome in outcomes:
                    if outcome == "deleted":
                        deleted += 1
                    elif outcome == "error":
                        errors += 1

            return OrphanGCResult(
                acquired_lock=True,
                scanned=len(snapshot_objects) + len(portal_objects),
                deleted=deleted,
                skipped_referenced=skipped_referenced,
                skipped_recent=skipped_recent,
                errors=errors,
            )


__all__ = [
    "DEFAULT_BUILD_TIMEOUT_SECONDS",
    "DEFAULT_PORTAL_BUILD_TIMEOUT_SECONDS",
    "DEFAULT_SEMANTIC_TIMEOUT_SECONDS",
    "MAX_PORTAL_FILES",
    "MAX_PORTAL_FILE_BYTES",
    "MAX_PORTAL_TOTAL_BYTES",
    "MIN_ORPHAN_GC_AGE_SECONDS",
    "ORPHAN_GC_LEADER_LOCK_KEY",
    "PORTAL_TRANSFER_CONCURRENCY",
    "BuildArtifacts",
    "IncrementalSnapshotBuilder",
    "LeaseLostError",
    "OrphanGCResult",
    "OrphanGarbageCollector",
    "PublishedSnapshotResult",
    "SeedOutcome",
    "SnapshotBuildError",
    "delete_pruned_snapshot_keys",
    "export_clean_sqlite_backup",
]
