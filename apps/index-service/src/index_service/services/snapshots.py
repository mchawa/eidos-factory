"""DB-free multi-repo Eidos index snapshot builder, store, config persistence, and Git poller."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import logging
import os
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from urllib.parse import urlparse

import fast_yaml
import orjson
from compression import zstd

from factory_core.contracts.index import IndexServiceError
from factory_core.contracts.mcp import validate_clone_url as _validate_remote_clone_url
from factory_core.forge_broker.base import redact_secret

_logger = logging.getLogger(__name__)

ForgeKind = Literal["github", "gitlab", "bare_git"]
_ENV_VAR_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_COMMIT_SHA_RE = re.compile(r"\A[0-9a-f]{7,64}\Z")
_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_SAFE_VER_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
_VALID_FORGES: frozenset[str] = frozenset({"github", "gitlab", "bare_git"})
_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")
_HARDENED_GIT_FLAGS: tuple[str, ...] = (
    "-c",
    "protocol.ext.allow=never",
    "-c",
    "http.followRedirects=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
)
_CHUNK_SIZE = 256 * 1024

DEFAULT_HISTORY_DEPTH = 500
DEFAULT_MAX_SNAPSHOTS = 5
DEFAULT_MAX_WORKTREES_PER_REPO = 4
DEFAULT_MAX_REBUILD_QUEUE = 4
DEFAULT_SNAPSHOT_TIMEOUT_SECONDS = 300


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _minimal_subprocess_env(*, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {key: os.environ[key] for key in _ALLOWLISTED_ENV_KEYS if key in os.environ}
    if extra:
        env.update(extra)
    return env


def _validate_branch_name(value: str, *, label: str = "branch") -> str:
    """Validate a Git branch name against option injection, refspec syntax, and traversal tokens."""
    cleaned = value.strip()
    if (
        not cleaned
        or cleaned.startswith("-")
        or cleaned.startswith("/")
        or cleaned.endswith("/")
        or ".." in cleaned
        or ":" in cleaned
        or "@{" in cleaned
        or any(
            ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch in ("~", "^", "?", "*", "[", "\\") for ch in cleaned
        )
    ):
        raise ValueError(f"Invalid {label}: {value!r}.")
    return cleaned


def _validate_api_base_url(value: str | None) -> str | None:
    """Validate an optional forge API base URL using fail-closed SSRF and credential checks."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return _validate_remote_clone_url(cleaned, allow_private_host=False, allow_loopback=False)


def validate_env_var_ref(value: str | None, *, label: str) -> str | None:
    """Validate that an optional credential reference is a safe env-var name (never a raw secret)."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not _ENV_VAR_NAME_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {label}: expected an environment variable name matching ^[A-Za-z_][A-Za-z0-9_]*$.")
    return cleaned


def validate_clone_url(url: str, *, forge: str) -> str:
    """Validate a repository clone URL or bare_git local path with fail-closed SSRF checks."""
    cleaned = url.strip()
    if not cleaned or any(ch in cleaned for ch in ("\x00", "\r", "\n")):
        raise ValueError("clone_url must be a non-empty string without control characters.")
    if cleaned.startswith("-"):
        raise ValueError("clone_url must not start with '-'.")
    if "://" in cleaned:
        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()
        if scheme in ("http", "https"):
            return _validate_remote_clone_url(cleaned, allow_private_host=False, allow_loopback=False)
        if scheme == "file":
            if forge != "bare_git":
                raise ValueError("file:// clone URLs are only permitted for forge='bare_git'.")
            if any(ch in cleaned for ch in ("?", "#", "\\")):
                raise ValueError("file:// clone_url must not contain query strings, fragments, or backslashes.")
            return cleaned
        raise ValueError(f"Unsupported clone_url scheme '{scheme}'.")
    if "::" in cleaned:
        raise ValueError("Unsupported git remote helper syntax in clone_url.")
    if forge != "bare_git":
        raise ValueError("Local filesystem paths are only permitted when forge='bare_git'.")
    return cleaned


def default_clone_url_for_repo(forge: str, slug: str, *, api_base_url: str | None = None) -> str | None:
    """Derive a default HTTPS clone URL for github/gitlab repos when clone_url is omitted."""
    clean_slug = slug.strip("/")
    if not clean_slug or "/" not in clean_slug:
        return None
    safe_api_base = _validate_api_base_url(api_base_url)
    if forge == "github":
        if safe_api_base:
            parsed = urlparse(safe_api_base)
            if parsed.scheme == "https" and parsed.netloc and parsed.hostname != "api.github.com":
                return f"{parsed.scheme}://{parsed.netloc}/{clean_slug}.git"
        return f"https://github.com/{clean_slug}.git"
    if forge == "gitlab":
        if safe_api_base:
            parsed = urlparse(safe_api_base)
            if parsed.scheme == "https" and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}/{clean_slug}.git"
        return f"https://gitlab.com/{clean_slug}.git"
    return None


@dataclass(frozen=True, slots=True)
class RepoIndexConfig:
    """Sanitized per-repository configuration managed by index-service (env-var refs only)."""

    repo_id: int
    slug: str
    forge: Literal["github", "gitlab", "bare_git"] = "github"
    default_branch: str = "main"
    clone_url: str | None = None
    local_path: str | None = None
    token_env: str | None = None
    webhook_secret_env: str | None = None
    api_base_url: str | None = None
    enabled: bool = True
    index_enabled: bool = True
    history_depth: int | None = None
    max_snapshots: int | None = None

    def __post_init__(self) -> None:
        if isinstance(self.repo_id, bool) or not isinstance(self.repo_id, int) or self.repo_id < 1:
            raise ValueError(f"repo_id must be a positive integer, got {self.repo_id!r}.")
        clean_slug = self.slug.strip("/").lower()
        if not clean_slug or any(ch in clean_slug for ch in ("\x00", "\r", "\n", "..")):
            raise ValueError(f"Invalid repository slug: {self.slug!r}.")
        object.__setattr__(self, "slug", clean_slug)
        if self.forge not in _VALID_FORGES:
            raise ValueError(f"Unsupported forge '{self.forge}'.")
        object.__setattr__(self, "default_branch", _validate_branch_name(self.default_branch, label="default_branch"))
        object.__setattr__(self, "token_env", validate_env_var_ref(self.token_env, label="token_env"))
        object.__setattr__(
            self,
            "webhook_secret_env",
            validate_env_var_ref(self.webhook_secret_env, label="webhook_secret_env"),
        )
        if self.clone_url is not None:
            cleaned_url = self.clone_url.strip()
            object.__setattr__(
                self,
                "clone_url",
                validate_clone_url(cleaned_url, forge=self.forge) if cleaned_url else None,
            )
        if self.api_base_url is not None:
            object.__setattr__(self, "api_base_url", _validate_api_base_url(self.api_base_url))
        if self.local_path is not None:
            lp = self.local_path.strip()
            if lp and (lp.startswith("-") or "::" in lp or any(ch in lp for ch in ("\x00", "\r", "\n"))):
                raise ValueError("Invalid local_path.")
            object.__setattr__(self, "local_path", lp or None)
        if self.history_depth is not None and (
            isinstance(self.history_depth, bool)
            or not isinstance(self.history_depth, int)
            or self.history_depth < 1
            or self.history_depth > 100_000
        ):
            raise ValueError("history_depth must be between 1 and 100000.")
        if self.max_snapshots is not None and (
            isinstance(self.max_snapshots, bool)
            or not isinstance(self.max_snapshots, int)
            or self.max_snapshots < 1
            or self.max_snapshots > 100
        ):
            raise ValueError("max_snapshots must be between 1 and 100.")

    def resolved_clone_source(self) -> str | None:
        if self.local_path:
            return self.local_path
        if self.clone_url:
            return self.clone_url
        return default_clone_url_for_repo(self.forge, self.slug, api_base_url=self.api_base_url)

    def to_sanitized_dict(self) -> dict[str, Any]:
        return {
            "repo_id": self.repo_id,
            "slug": self.slug,
            "forge": self.forge,
            "default_branch": self.default_branch,
            "clone_url": self.clone_url,
            "local_path": self.local_path,
            "token_env": self.token_env,
            "webhook_secret_env": self.webhook_secret_env,
            "api_base_url": self.api_base_url,
            "enabled": self.enabled,
            "index_enabled": self.index_enabled,
            "history_depth": self.history_depth,
            "max_snapshots": self.max_snapshots,
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> RepoIndexConfig:
        raw_id = data.get("repo_id", data.get("id"))
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            raise ValueError("Each repo entry requires an integer 'repo_id'.")
        return cls(
            repo_id=raw_id,
            slug=str(data.get("slug") or ""),
            forge=cast(ForgeKind, str(data.get("forge") or "github")),
            default_branch=str(data.get("default_branch") or "main"),
            clone_url=str(data["clone_url"]) if data.get("clone_url") is not None else None,
            local_path=str(data["local_path"]) if data.get("local_path") is not None else None,
            token_env=str(data["token_env"]) if data.get("token_env") is not None else None,
            webhook_secret_env=str(data["webhook_secret_env"]) if data.get("webhook_secret_env") is not None else None,
            api_base_url=str(data["api_base_url"]) if data.get("api_base_url") is not None else None,
            enabled=bool(data.get("enabled", True)),
            index_enabled=bool(data.get("index_enabled", True)),
            history_depth=data.get("history_depth", data.get("index_history_depth")),
            max_snapshots=data.get("max_snapshots", data.get("index_max_snapshots")),
        )


@dataclass(frozen=True, slots=True)
class SnapshotManifest:
    """Immutable metadata for a built Eidos index.db snapshot keyed by (repo_id, commit_sha, schemas)."""

    repo_id: int
    commit_sha: str
    schema_version: str
    embedding_schema_version: str
    uncompressed_sha256: str
    uncompressed_bytes: int
    wire_sha256_zstd: str
    wire_bytes_zstd: int
    wire_sha256_gzip: str
    wire_bytes_gzip: int
    has_embeddings: bool
    built_at: str
    embedding_warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SnapshotManifest:
        return cls(
            repo_id=int(data["repo_id"]),
            commit_sha=str(data["commit_sha"]),
            schema_version=str(data["schema_version"]),
            embedding_schema_version=str(data.get("embedding_schema_version") or ""),
            uncompressed_sha256=str(data["uncompressed_sha256"]),
            uncompressed_bytes=int(data["uncompressed_bytes"]),
            wire_sha256_zstd=str(data["wire_sha256_zstd"]),
            wire_bytes_zstd=int(data["wire_bytes_zstd"]),
            wire_sha256_gzip=str(data["wire_sha256_gzip"]),
            wire_bytes_gzip=int(data["wire_bytes_gzip"]),
            has_embeddings=bool(data.get("has_embeddings", False)),
            built_at=str(data["built_at"]),
            embedding_warning=str(data["embedding_warning"]) if data.get("embedding_warning") is not None else None,
        )


class SnapshotStore(Protocol):
    """Storage contract for immutable index.db snapshots (filesystem today; S3/GCS compatible)."""

    def publish_snapshot(
        self,
        *,
        repo_id: int,
        commit_sha: str,
        schema_version: str,
        embedding_schema_version: str,
        uncompressed_db_path: Path,
        has_embeddings: bool,
        max_snapshots: int,
        embedding_warning: str | None = None,
        update_latest: bool = True,
    ) -> SnapshotManifest:
        """Atomically compress, hash, store, optionally mark latest, and prune snapshots for repo_id."""
        ...

    def get_snapshot(
        self,
        repo_id: int,
        sha: str = "latest",
        *,
        encoding: Literal["zstd", "gzip"] = "zstd",
    ) -> tuple[SnapshotManifest, Path] | None:
        """Return (SnapshotManifest, artifact_path) for (repo_id, sha, encoding), or None."""
        ...

    def list_manifests(self, repo_id: int) -> list[SnapshotManifest]:
        """Return stored SnapshotManifest records for repo_id ordered newest-first."""
        ...

    def get_latest_manifest(self, repo_id: int) -> SnapshotManifest | None:
        """Return the latest published SnapshotManifest for repo_id, or None."""
        ...


def _atomic_write_bytes(dest: Path, data: bytes, *, mode: int = 0o644) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _sanitize_version_segment(value: str, *, fallback: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return fallback
    if not _SAFE_VER_RE.fullmatch(cleaned):
        return re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned)[:64] or fallback
    return cleaned


def _validate_sha_segment(sha: str) -> str:
    cleaned = sha.strip().lower()
    if not _COMMIT_SHA_RE.fullmatch(cleaned):
        raise IndexServiceError(f"Invalid commit SHA: '{sha}'.", status_code=400, public_message="Invalid commit SHA.")
    return cleaned


def _validate_repo_id(repo_id: int) -> int:
    if isinstance(repo_id, bool) or not isinstance(repo_id, int) or repo_id < 1:
        raise IndexServiceError("Invalid repo_id.", status_code=400, public_message="Invalid repo_id.")
    return repo_id


class FilesystemSnapshotStore:
    """Atomic local-filesystem / RWO-PVC SnapshotStore keyed by (repo_id, commit_sha, schema_version, emb_ver)."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _repo_dir(self, repo_id: int) -> Path:
        rid = _validate_repo_id(repo_id)
        return self.root_dir / "repos" / str(rid)

    def _snapshots_root(self, repo_id: int) -> Path:
        return self._repo_dir(repo_id) / "snapshots"

    def _latest_path(self, repo_id: int) -> Path:
        return self._repo_dir(repo_id) / "latest.json"

    def _snapshot_key_dir(
        self,
        repo_id: int,
        commit_sha: str,
        schema_version: str,
        embedding_schema_version: str,
    ) -> Path:
        safe_sha = _validate_sha_segment(commit_sha)
        sv = _sanitize_version_segment(schema_version, fallback="v0")
        ev = _sanitize_version_segment(embedding_schema_version, fallback="none")
        candidate = (self._snapshots_root(repo_id) / safe_sha / f"{sv}__{ev}").resolve()
        if not candidate.is_relative_to(self.root_dir):
            raise IndexServiceError("Snapshot path escapes root directory.", status_code=400)
        return candidate

    @staticmethod
    def _resolve_artifact_path(key_dir: Path, manifest: SnapshotManifest, ext: str) -> Path | None:
        digest = manifest.uncompressed_sha256.strip().lower()
        if _SHA256_RE.fullmatch(digest):
            addressed = key_dir / f"index.{digest[:16]}.db.{ext}"
            if addressed.is_file():
                return addressed
        legacy = key_dir / f"index.db.{ext}"
        return legacy if legacy.is_file() else None

    def publish_snapshot(
        self,
        *,
        repo_id: int,
        commit_sha: str,
        schema_version: str,
        embedding_schema_version: str,
        uncompressed_db_path: Path,
        has_embeddings: bool,
        max_snapshots: int,
        embedding_warning: str | None = None,
        update_latest: bool = True,
    ) -> SnapshotManifest:
        safe_sha = _validate_sha_segment(commit_sha)
        raw_bytes = uncompressed_db_path.read_bytes()
        uncompressed_sha = hashlib.sha256(raw_bytes).hexdigest()

        zstd_bytes = zstd.compress(raw_bytes)
        zstd_sha = hashlib.sha256(zstd_bytes).hexdigest()

        gzip_bytes = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
        gzip_sha = hashlib.sha256(gzip_bytes).hexdigest()

        manifest = SnapshotManifest(
            repo_id=_validate_repo_id(repo_id),
            commit_sha=safe_sha,
            schema_version=schema_version,
            embedding_schema_version=embedding_schema_version,
            uncompressed_sha256=uncompressed_sha,
            uncompressed_bytes=len(raw_bytes),
            wire_sha256_zstd=zstd_sha,
            wire_bytes_zstd=len(zstd_bytes),
            wire_sha256_gzip=gzip_sha,
            wire_bytes_gzip=len(gzip_bytes),
            has_embeddings=bool(has_embeddings),
            built_at=_utc_now_iso(),
            embedding_warning=embedding_warning,
        )

        target_dir = self._snapshot_key_dir(repo_id, safe_sha, schema_version, embedding_schema_version)
        target_dir.mkdir(parents=True, exist_ok=True)
        digest_prefix = uncompressed_sha[:16]
        _atomic_write_bytes(target_dir / f"index.{digest_prefix}.db.zst", zstd_bytes)
        _atomic_write_bytes(target_dir / f"index.{digest_prefix}.db.gz", gzip_bytes)
        manifest_bytes = orjson.dumps(manifest.to_dict(), option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS)
        _atomic_write_bytes(target_dir / "manifest.json", manifest_bytes)
        if update_latest or not self._latest_path(repo_id).is_file():
            _atomic_write_bytes(self._latest_path(repo_id), manifest_bytes)

        self._prune_old_snapshots(repo_id, keep=max(1, max_snapshots), pinned_dir=target_dir)
        return manifest

    def _prune_old_snapshots(self, repo_id: int, *, keep: int, pinned_dir: Path | None = None) -> None:
        snaps_root = self._snapshots_root(repo_id)
        if not snaps_root.is_dir():
            return
        pinned_dirs: set[Path] = set()
        if pinned_dir is not None:
            pinned_dirs.add(pinned_dir.resolve())
        latest_manifest = self.get_latest_manifest(repo_id)
        if latest_manifest is not None:
            with contextlib.suppress(IndexServiceError):
                pinned_dirs.add(
                    self._snapshot_key_dir(
                        repo_id,
                        latest_manifest.commit_sha,
                        latest_manifest.schema_version,
                        latest_manifest.embedding_schema_version,
                    ).resolve()
                )

        entries: list[tuple[str, Path]] = []
        for manifest_file in snaps_root.glob("*/*/manifest.json"):
            try:
                parsed = orjson.loads(manifest_file.read_bytes())
                built_at = str(parsed.get("built_at") or "")
            except (OSError, orjson.JSONDecodeError):
                built_at = ""
            entries.append((built_at, manifest_file.parent.resolve()))
        entries.sort(key=lambda item: item[0], reverse=True)
        for _built_at, snap_dir in entries[keep:]:
            if snap_dir in pinned_dirs:
                continue
            with contextlib.suppress(OSError):
                shutil.rmtree(snap_dir, ignore_errors=True)
            parent_sha_dir = snap_dir.parent
            with contextlib.suppress(OSError):
                if parent_sha_dir.is_dir() and not any(parent_sha_dir.iterdir()):
                    parent_sha_dir.rmdir()

    def get_latest_manifest(self, repo_id: int) -> SnapshotManifest | None:
        latest = self._latest_path(repo_id)
        if not latest.is_file():
            return None
        try:
            data = orjson.loads(latest.read_bytes())
        except (OSError, orjson.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        try:
            return SnapshotManifest.from_dict(data)
        except (KeyError, TypeError, ValueError):
            return None

    def list_manifests(self, repo_id: int) -> list[SnapshotManifest]:
        snaps_root = self._snapshots_root(repo_id)
        if not snaps_root.is_dir():
            return []
        items: list[SnapshotManifest] = []
        for manifest_file in snaps_root.glob("*/*/manifest.json"):
            try:
                data = orjson.loads(manifest_file.read_bytes())
                if isinstance(data, dict):
                    items.append(SnapshotManifest.from_dict(data))
            except (OSError, orjson.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
        items.sort(key=lambda m: m.built_at, reverse=True)
        return items

    def get_snapshot(
        self,
        repo_id: int,
        sha: str = "latest",
        *,
        encoding: Literal["zstd", "gzip"] = "zstd",
    ) -> tuple[SnapshotManifest, Path] | None:
        if encoding not in ("zstd", "gzip"):
            raise IndexServiceError("Unsupported snapshot encoding.", status_code=400)
        ext = "zst" if encoding == "zstd" else "gz"
        norm_sha = (sha or "latest").strip().lower()

        if norm_sha == "latest":
            manifest = self.get_latest_manifest(repo_id)
            if manifest is None:
                return None
            key_dir = self._snapshot_key_dir(
                repo_id,
                manifest.commit_sha,
                manifest.schema_version,
                manifest.embedding_schema_version,
            )
            artifact = self._resolve_artifact_path(key_dir, manifest, ext)
            return (manifest, artifact) if artifact is not None else None

        safe_sha = _validate_sha_segment(norm_sha)
        snaps_root = self._snapshots_root(repo_id)
        if not snaps_root.is_dir():
            return None

        # Exact match first; fall back to unique prefix match for abbreviated SHAs (>=7 chars)
        candidates: list[tuple[SnapshotManifest, Path]] = []
        for manifest in self.list_manifests(repo_id):
            if manifest.commit_sha == safe_sha or manifest.commit_sha.startswith(safe_sha):
                key_dir = self._snapshot_key_dir(
                    repo_id,
                    manifest.commit_sha,
                    manifest.schema_version,
                    manifest.embedding_schema_version,
                )
                artifact = self._resolve_artifact_path(key_dir, manifest, ext)
                if artifact is not None:
                    candidates.append((manifest, artifact))
        if not candidates:
            return None
        return candidates[0]


def load_repos_config_file(path: str | Path) -> tuple[dict[str, Any], list[RepoIndexConfig]]:
    """Load global settings and multi-repo entries from a YAML or JSON config file."""
    cfg_path = Path(path)
    raw = cfg_path.read_text(encoding="utf-8")
    parsed = orjson.loads(raw) if cfg_path.suffix.lower() == ".json" else fast_yaml.safe_load(raw)
    if not isinstance(parsed, Mapping):
        raise ValueError(f"Repos config file '{cfg_path}' must contain a mapping object.")
    raw_repos = parsed.get("repos") or []
    if not isinstance(raw_repos, Sequence) or isinstance(raw_repos, (str, bytes)):
        raise ValueError("'repos' in repos config file must be a list.")
    repos = [
        RepoIndexConfig.from_mapping(cast(Mapping[str, Any], item)) for item in raw_repos if isinstance(item, Mapping)
    ]
    globals_cfg = {
        key: parsed[key]
        for key in ("enable_embeddings", "history_depth", "max_snapshots", "poll_interval_seconds")
        if key in parsed
    }
    return globals_cfg, repos


@dataclass
class _RepoRuntimeStatus:
    last_error: str | None = None
    last_built_at: str | None = None
    rebuilding: bool = False


class IndexSnapshotBuilder:
    """Multi-repo Git mirror manager, LRU worktree cache, Eidos snapshot builder, config store, and poller."""

    def __init__(
        self,
        *,
        snapshot_dir: str | Path,
        store: SnapshotStore | None = None,
        eidos_binary: str = "eidos",
        model_dir: str | Path | None = None,
        enable_embeddings: bool = False,
        history_depth: int = DEFAULT_HISTORY_DEPTH,
        max_snapshots: int = DEFAULT_MAX_SNAPSHOTS,
        max_worktrees_per_repo: int = DEFAULT_MAX_WORKTREES_PER_REPO,
        max_rebuild_queue: int = DEFAULT_MAX_REBUILD_QUEUE,
        poll_interval_seconds: int = 0,
        build_timeout_seconds: int = DEFAULT_SNAPSHOT_TIMEOUT_SECONDS,
        host_env: Mapping[str, str] | None = None,
        repos: Sequence[RepoIndexConfig] = (),
        load_persisted_config: bool = True,
    ) -> None:
        if history_depth < 1 or history_depth > 100_000:
            raise ValueError("history_depth must be between 1 and 100000.")
        if max_snapshots < 1 or max_snapshots > 100:
            raise ValueError("max_snapshots must be between 1 and 100.")
        if max_worktrees_per_repo < 1:
            raise ValueError("max_worktrees_per_repo must be >= 1.")
        if max_rebuild_queue < 1:
            raise ValueError("max_rebuild_queue must be >= 1.")
        if poll_interval_seconds < 0 or poll_interval_seconds > 86_400:
            raise ValueError("poll_interval_seconds must be between 0 and 86400.")

        self.snapshot_dir = Path(snapshot_dir).resolve()
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.store: SnapshotStore = store or FilesystemSnapshotStore(self.snapshot_dir)
        self.eidos_binary = eidos_binary
        self.model_dir = Path(model_dir).resolve() if model_dir is not None else None
        self.enable_embeddings = bool(enable_embeddings)
        self.history_depth = int(history_depth)
        self.max_snapshots = int(max_snapshots)
        self.max_worktrees_per_repo = int(max_worktrees_per_repo)
        self.max_rebuild_queue = int(max_rebuild_queue)
        self.poll_interval_seconds = int(poll_interval_seconds)
        self.build_timeout_seconds = int(build_timeout_seconds)
        self._host_env = host_env

        self._repos: dict[int, RepoIndexConfig] = {}
        self._repo_status: dict[int, _RepoRuntimeStatus] = {}
        self._worktree_lru: dict[int, OrderedDict[str, Path]] = {}
        self._worktree_lock = threading.Lock()
        self._repo_locks: dict[int, asyncio.Lock] = {}
        self._inflight: dict[tuple[int, str], asyncio.Task[SnapshotManifest]] = {}
        self._queued_keys: set[tuple[int, str]] = set()
        self._pending_count: int = 0
        self._queue_guard: asyncio.Lock | None = None
        self._queue_guard_loop: asyncio.AbstractEventLoop | None = None
        self._poller_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

        if load_persisted_config:
            self._load_admin_config_if_present()
        for repo in repos:
            self._repos[repo.repo_id] = repo

    @property
    def admin_config_path(self) -> Path:
        return self.snapshot_dir / "admin_config.json"

    def _get_queue_guard(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._queue_guard is None or self._queue_guard_loop is not loop:
            self._queue_guard = asyncio.Lock()
            self._queue_guard_loop = loop
        return self._queue_guard

    def _get_repo_lock(self, repo_id: int) -> asyncio.Lock:
        lock = self._repo_locks.get(repo_id)
        if lock is None:
            lock = asyncio.Lock()
            self._repo_locks[repo_id] = lock
        return lock

    def _env_source(self) -> Mapping[str, str]:
        return os.environ if self._host_env is None else self._host_env

    def _load_admin_config_if_present(self) -> None:
        cfg_path = self.admin_config_path
        if not cfg_path.is_file():
            return
        try:
            data = orjson.loads(cfg_path.read_bytes())
        except (OSError, orjson.JSONDecodeError) as exc:
            _logger.warning("Ignoring unreadable persisted admin_config.json: %s", exc)
            return
        if not isinstance(data, Mapping):
            return
        if "enable_embeddings" in data:
            self.enable_embeddings = bool(data["enable_embeddings"])
        history_depth = data.get("history_depth")
        if isinstance(history_depth, int) and not isinstance(history_depth, bool) and 1 <= history_depth <= 100_000:
            self.history_depth = int(history_depth)
        max_snapshots = data.get("max_snapshots")
        if isinstance(max_snapshots, int) and not isinstance(max_snapshots, bool) and 1 <= max_snapshots <= 100:
            self.max_snapshots = int(max_snapshots)
        poll_interval = data.get("poll_interval_seconds")
        if isinstance(poll_interval, int) and not isinstance(poll_interval, bool) and 0 <= poll_interval <= 86_400:
            self.poll_interval_seconds = int(poll_interval)
        raw_repos = data.get("repos")
        if isinstance(raw_repos, list):
            loaded: dict[int, RepoIndexConfig] = {}
            for item in raw_repos:
                if not isinstance(item, Mapping):
                    continue
                try:
                    rc = RepoIndexConfig.from_mapping(item)
                    loaded[rc.repo_id] = rc
                except ValueError as exc:
                    _logger.warning("Skipping invalid repo entry in admin_config.json: %s", exc)
            self._repos = loaded

    def apply_admin_config(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Validate, apply, and atomically persist sanitized multi-repo config (0o600, env-var refs only)."""
        if "enable_embeddings" in payload:
            if not isinstance(payload["enable_embeddings"], bool):
                raise ValueError("'enable_embeddings' must be a boolean.")
            enable_embeddings = payload["enable_embeddings"]
        else:
            enable_embeddings = self.enable_embeddings

        if "history_depth" in payload and payload["history_depth"] is not None:
            hd = payload["history_depth"]
            if isinstance(hd, bool) or not isinstance(hd, int) or hd < 1 or hd > 100_000:
                raise ValueError("'history_depth' must be an integer between 1 and 100000.")
            history_depth = hd
        else:
            history_depth = self.history_depth

        if "max_snapshots" in payload and payload["max_snapshots"] is not None:
            ms = payload["max_snapshots"]
            if isinstance(ms, bool) or not isinstance(ms, int) or ms < 1 or ms > 100:
                raise ValueError("'max_snapshots' must be an integer between 1 and 100.")
            max_snapshots = ms
        else:
            max_snapshots = self.max_snapshots

        if "poll_interval_seconds" in payload and payload["poll_interval_seconds"] is not None:
            pi = payload["poll_interval_seconds"]
            if isinstance(pi, bool) or not isinstance(pi, int) or pi < 0 or pi > 86_400:
                raise ValueError("'poll_interval_seconds' must be an integer between 0 and 86400.")
            poll_interval_seconds = pi
        else:
            poll_interval_seconds = self.poll_interval_seconds

        new_repos = dict(self._repos)
        if "repos" in payload:
            raw_repos = payload["repos"]
            if not isinstance(raw_repos, list):
                raise ValueError("'repos' must be a list of repository objects.")
            parsed_repos: dict[int, RepoIndexConfig] = {}
            for item in raw_repos:
                if not isinstance(item, Mapping):
                    raise ValueError("Each item in 'repos' must be a JSON object.")
                raw_local_path = item.get("local_path")
                if raw_local_path is not None and (not isinstance(raw_local_path, str) or raw_local_path.strip() != ""):
                    raise ValueError(
                        "'local_path' cannot be set via admin HTTP API; configure local paths via CLI or repos config."
                    )
                rc = RepoIndexConfig.from_mapping(item)
                parsed_repos[rc.repo_id] = rc
            new_repos = parsed_repos

        self.enable_embeddings = enable_embeddings
        self.history_depth = history_depth
        self.max_snapshots = max_snapshots
        self.poll_interval_seconds = poll_interval_seconds
        self._repos = new_repos

        persisted = {
            "enable_embeddings": self.enable_embeddings,
            "history_depth": self.history_depth,
            "max_snapshots": self.max_snapshots,
            "poll_interval_seconds": self.poll_interval_seconds,
            "repos": [r.to_sanitized_dict() for r in sorted(self._repos.values(), key=lambda x: x.repo_id)],
            "updated_at": _utc_now_iso(),
        }
        _atomic_write_bytes(
            self.admin_config_path,
            orjson.dumps(persisted, option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS),
            mode=0o600,
        )
        return self.get_sanitized_config()

    def get_sanitized_config(self) -> dict[str, Any]:
        """Return sanitized runtime config (env-var refs only; zero raw secrets)."""
        return {
            "enable_embeddings": self.enable_embeddings,
            "history_depth": self.history_depth,
            "max_snapshots": self.max_snapshots,
            "poll_interval_seconds": self.poll_interval_seconds,
            "model_dir": str(self.model_dir) if self.model_dir is not None else None,
            "repos": [r.to_sanitized_dict() for r in sorted(self._repos.values(), key=lambda x: x.repo_id)],
        }

    def list_repos(self) -> list[RepoIndexConfig]:
        return sorted(self._repos.values(), key=lambda r: r.repo_id)

    def get_repo(self, repo_id: int) -> RepoIndexConfig | None:
        return self._repos.get(repo_id)

    def find_repo_by_forge_slug(self, forge: str, slug: str) -> RepoIndexConfig | None:
        norm = slug.strip("/").lower()
        for repo in self._repos.values():
            if repo.forge == forge and repo.slug == norm:
                return repo
        return None

    def list_repo_summaries(self) -> list[dict[str, Any]]:
        """Return public GET /v1/repos entries combining config and live snapshot manifests."""
        summaries: list[dict[str, Any]] = []
        for repo in self.list_repos():
            manifests = self.store.list_manifests(repo.repo_id)
            latest = self.store.get_latest_manifest(repo.repo_id)
            status = self._repo_status.get(repo.repo_id)
            summaries.append(
                {
                    "repo_id": repo.repo_id,
                    "slug": repo.slug,
                    "forge": repo.forge,
                    "default_branch": repo.default_branch,
                    "enabled": repo.enabled,
                    "index_enabled": repo.index_enabled,
                    "history_depth": repo.history_depth or self.history_depth,
                    "max_snapshots": repo.max_snapshots or self.max_snapshots,
                    "latest_sha": latest.commit_sha if latest is not None else None,
                    "latest_built_at": latest.built_at if latest is not None else None,
                    "snapshot_count": len(manifests),
                    "schema_version": latest.schema_version if latest is not None else None,
                    "embedding_schema_version": latest.embedding_schema_version if latest is not None else None,
                    "has_embeddings": latest.has_embeddings if latest is not None else False,
                    "embedding_warning": latest.embedding_warning if latest is not None else None,
                    "rebuilding": bool(status.rebuilding) if status is not None else False,
                    "last_error": status.last_error if status is not None else None,
                }
            )
        return summaries

    def _mirror_dir(self, repo_id: int) -> Path:
        return self.snapshot_dir / "repos" / str(repo_id) / "mirror.git"

    def _worktrees_dir(self, repo_id: int) -> Path:
        return self.snapshot_dir / "repos" / str(repo_id) / "worktrees"

    def resolve_worktree_path(self, repo_id: int, sha: str | None = None) -> Path | None:
        """Resolve an existing checked-out worktree (or local_path) for (repo_id, sha)."""
        repo = self._repos.get(repo_id)
        if repo is None:
            return None
        if sha is not None:
            safe_sha = _validate_sha_segment(sha)
            with self._worktree_lock:
                lru = self._worktree_lru.get(repo_id)
                if lru is not None:
                    for key, path in list(lru.items()):
                        if (key == safe_sha or key.startswith(safe_sha)) and path.is_dir():
                            lru.move_to_end(key)
                            return path
            # Fallback to direct worktree directory on disk after restart
            wt_dir = self._worktrees_dir(repo_id) / safe_sha
            if wt_dir.is_dir():
                return wt_dir
            return None

        latest_manifest = self.store.get_latest_manifest(repo_id)
        if latest_manifest is not None:
            wt_dir = self._worktrees_dir(repo_id) / latest_manifest.commit_sha
            if wt_dir.is_dir():
                return wt_dir
        with self._worktree_lock:
            lru = self._worktree_lru.get(repo_id)
            if lru:
                latest_key = next(reversed(lru))
                latest_path = lru[latest_key]
                if latest_path.is_dir():
                    return latest_path
        if repo.local_path and Path(repo.local_path).is_dir():
            return Path(repo.local_path)
        return None

    def _run_git(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        repo: RepoIndexConfig,
        timeout: int = 120,
    ) -> str:
        secret = ""
        if repo.token_env:
            secret = str(self._env_source().get(repo.token_env) or "").strip()

        source = repo.resolved_clone_source() or ""
        is_local_source = bool(repo.local_path) or (
            repo.forge == "bare_git" and bool(source) and (source.startswith("file://") or "://" not in source)
        )
        git_flags = list(_HARDENED_GIT_FLAGS)
        if not is_local_source:
            git_flags.extend(["-c", "protocol.file.allow=never"])

        env = _minimal_subprocess_env(extra={"GIT_TERMINAL_PROMPT": "0"})
        askpass_tmp: tempfile.TemporaryDirectory[str] | None = None
        try:
            if secret:
                askpass_tmp = tempfile.TemporaryDirectory(prefix="eidos-askpass-")
                os.chmod(askpass_tmp.name, 0o700)
                script_path = Path(askpass_tmp.name) / "askpass.sh"
                username = "oauth2" if repo.forge == "gitlab" else "x-access-token"
                script_content = (
                    "#!/bin/sh\n"
                    'case "$1" in\n'
                    f'  *Username*|*username*) printf "%s\\n" "{username}" ;;\n'
                    '  *) printf "%s\\n" "$EIDOS_GIT_ASKPASS_TOKEN" ;;\n'
                    "esac\n"
                )
                script_path.write_text(script_content, encoding="utf-8")
                os.chmod(script_path, stat.S_IRWXU)
                env["GIT_ASKPASS"] = str(script_path)
                env["EIDOS_GIT_ASKPASS_TOKEN"] = secret

            proc = subprocess.run(
                ["git", *git_flags, *args],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                timeout=timeout,
                check=False,
            )
            if proc.returncode != 0:
                detail = redact_secret((proc.stderr or proc.stdout).strip(), secret)[:300]
                raise IndexServiceError(
                    f"git {' '.join(args[:3])} failed (exit {proc.returncode}): {detail}",
                    status_code=502,
                    public_message="Repository sync failed.",
                )
            return proc.stdout.strip()
        except subprocess.TimeoutExpired as exc:
            raise IndexServiceError(
                f"git {' '.join(args[:3])} timed out after {timeout}s.",
                status_code=504,
                public_message="Repository sync timed out.",
            ) from exc
        finally:
            if askpass_tmp is not None:
                with contextlib.suppress(OSError):
                    askpass_tmp.cleanup()

    def _sync_mirror_and_resolve_sha(
        self,
        repo: RepoIndexConfig,
        *,
        requested_sha: str | None = None,
        branch: str | None = None,
    ) -> tuple[Path, str, bool]:
        source = repo.resolved_clone_source()
        if not source:
            raise IndexServiceError(
                f"Repository {repo.repo_id} ({repo.slug}) has no clone_url or local_path configured.",
                status_code=400,
                public_message="Repository has no clone URL configured.",
            )
        if branch is not None:
            try:
                target_branch = _validate_branch_name(branch, label="branch")
            except ValueError as exc:
                raise IndexServiceError(str(exc), status_code=400, public_message="Invalid branch name.") from exc
        else:
            target_branch = repo.default_branch
        depth = repo.history_depth or self.history_depth
        mirror = self._mirror_dir(repo.repo_id)
        mirror.parent.mkdir(parents=True, exist_ok=True)

        if not (mirror / "HEAD").is_file():
            self._run_git(
                ["init", "--bare", str(mirror)],
                repo=repo,
            )
            self._run_git(
                ["remote", "add", "origin", source],
                cwd=mirror,
                repo=repo,
            )
        else:
            self._run_git(
                ["remote", "set-url", "origin", source],
                cwd=mirror,
                repo=repo,
            )

        refspec = f"+refs/heads/{target_branch}:refs/heads/{target_branch}"
        self._run_git(
            ["fetch", "--depth", str(depth), "--no-tags", "origin", refspec],
            cwd=mirror,
            repo=repo,
        )

        if requested_sha:
            safe_req = _validate_sha_segment(requested_sha)
            try:
                resolved = self._run_git(["rev-parse", "--verify", f"{safe_req}^{{commit}}"], cwd=mirror, repo=repo)
            except IndexServiceError:
                self._run_git(["fetch", "--depth", "1", "origin", safe_req], cwd=mirror, repo=repo)
                resolved = self._run_git(["rev-parse", "--verify", f"{safe_req}^{{commit}}"], cwd=mirror, repo=repo)
            resolved_sha = _validate_sha_segment(resolved)
            is_default_head = False
            if target_branch == repo.default_branch:
                try:
                    default_head = _validate_sha_segment(
                        self._run_git(
                            ["rev-parse", "--verify", f"refs/heads/{repo.default_branch}"],
                            cwd=mirror,
                            repo=repo,
                        )
                    )
                    is_default_head = resolved_sha == default_head
                except IndexServiceError:
                    is_default_head = False
        else:
            resolved = self._run_git(["rev-parse", "--verify", f"refs/heads/{target_branch}"], cwd=mirror, repo=repo)
            resolved_sha = _validate_sha_segment(resolved)
            is_default_head = target_branch == repo.default_branch

        return mirror, resolved_sha, is_default_head

    def _ensure_worktree(self, repo: RepoIndexConfig, mirror: Path, commit_sha: str) -> Path:
        wt_root = self._worktrees_dir(repo.repo_id)
        wt_root.mkdir(parents=True, exist_ok=True)
        wt_dir = (wt_root / commit_sha).resolve()
        if not wt_dir.is_relative_to(self.snapshot_dir):
            raise IndexServiceError("Worktree path escapes snapshot directory.", status_code=400)

        if not wt_dir.is_dir():
            self._run_git(["worktree", "prune"], cwd=mirror, repo=repo)
            self._run_git(
                ["worktree", "add", "--detach", "--force", str(wt_dir), commit_sha],
                cwd=mirror,
                repo=repo,
            )

        evicted: list[Path] = []
        with self._worktree_lock:
            lru = self._worktree_lru.setdefault(repo.repo_id, OrderedDict())
            lru[commit_sha] = wt_dir
            lru.move_to_end(commit_sha)

            while len(lru) > self.max_worktrees_per_repo:
                old_sha, old_dir = lru.popitem(last=False)
                if old_sha == commit_sha:
                    lru[old_sha] = old_dir
                    break
                evicted.append(old_dir)

        for old_dir in evicted:
            with contextlib.suppress(IndexServiceError, OSError):
                self._run_git(["worktree", "remove", "--force", str(old_dir)], cwd=mirror, repo=repo)
            with contextlib.suppress(OSError):
                shutil.rmtree(old_dir, ignore_errors=True)

        return wt_dir

    def _run_eidos_cli(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        extra_env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.eidos_binary, *args],
            cwd=cwd,
            env=_minimal_subprocess_env(extra=extra_env),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            timeout=self.build_timeout_seconds,
            check=False,
        )

    @staticmethod
    def _export_clean_sqlite_backup(src_db: Path, dst_db: Path) -> tuple[str, str, bool]:
        """Export a self-contained SQLite copy via online backup() and read schema/embedding metadata."""
        if not src_db.is_file():
            raise IndexServiceError(
                f"Expected Eidos index database at '{src_db}' was not created.",
                status_code=502,
                public_message="Index build did not produce index.db.",
            )
        with (
            contextlib.closing(sqlite3.connect(str(src_db), timeout=30.0)) as src_conn,
            contextlib.closing(sqlite3.connect(str(dst_db), timeout=30.0)) as dst_conn,
        ):
            src_conn.backup(dst_conn)
            dst_conn.execute("PRAGMA journal_mode = DELETE;")
            dst_conn.commit()
            rows = dict(dst_conn.execute("SELECT key, value FROM metadata;").fetchall())
            schema_ver = str(rows.get("schema_version") or "unknown").strip()
            emb_ver = str(rows.get("embedding_schema_ver") or "").strip()
            has_embeddings = False
            table_check = dst_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='spec_embeddings';"
            ).fetchone()
            if table_check is not None:
                count_row = dst_conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()
                has_embeddings = bool(count_row and int(count_row[0]) > 0)
            return schema_ver, emb_ver, has_embeddings

    def build_snapshot_sync(
        self,
        repo_id: int,
        *,
        sha: str | None = None,
        branch: str | None = None,
    ) -> SnapshotManifest:
        """Synchronously fetch, check out worktree, build index (+ optional semantic embeddings), and publish."""
        rid = _validate_repo_id(repo_id)
        repo = self._repos.get(rid)
        if repo is None:
            raise IndexServiceError(f"Unknown repo_id {rid}.", status_code=404, public_message="Repository not found.")
        if not repo.enabled or not repo.index_enabled:
            raise IndexServiceError(
                f"Indexing is disabled for repo_id {rid}.",
                status_code=409,
                public_message="Repository indexing is disabled.",
            )
        if branch is not None:
            try:
                branch = _validate_branch_name(branch, label="branch")
            except ValueError as exc:
                raise IndexServiceError(str(exc), status_code=400, public_message="Invalid branch name.") from exc

        status = self._repo_status.setdefault(rid, _RepoRuntimeStatus())
        status.rebuilding = True
        try:
            mirror, resolved_sha, is_default_head = self._sync_mirror_and_resolve_sha(
                repo,
                requested_sha=sha,
                branch=branch,
            )
            wt_dir = self._ensure_worktree(repo, mirror, resolved_sha)

            sync_proc = self._run_eidos_cli(["index", "sync", "--no-semantic", "--json"], cwd=wt_dir)
            if sync_proc.returncode != 0:
                detail = (sync_proc.stderr or sync_proc.stdout).strip()[:300]
                raise IndexServiceError(
                    f"eidos index sync failed (exit {sync_proc.returncode}): {detail}",
                    status_code=502,
                    public_message="Index build failed.",
                )

            embedding_warning: str | None = None
            if self.enable_embeddings:
                extra_env: dict[str, str] = {}
                sem_args = ["index", "semantic", "sync"]
                if self.model_dir is not None:
                    extra_env["EIDOS_SEMANTIC_MODEL_DIR"] = str(self.model_dir)
                    sem_args.extend(["--model-dir", str(self.model_dir)])
                sem_args.append("--json")
                sem_proc = self._run_eidos_cli(sem_args, cwd=wt_dir, extra_env=extra_env)
                if sem_proc.returncode != 0:
                    embedding_warning = (sem_proc.stderr or sem_proc.stdout).strip()[:200] or "semantic sync failed"
                    _logger.warning(
                        "Semantic sync skipped for repo %s@%s: %s",
                        repo.slug,
                        resolved_sha[:12],
                        embedding_warning,
                    )

            src_db = wt_dir / "eidos" / ".cache" / "index.db"
            with tempfile.TemporaryDirectory(prefix="eidos-snap-export-") as tmp_dir:
                exported_db = Path(tmp_dir) / "index.db"
                schema_ver, emb_ver, has_embeddings = self._export_clean_sqlite_backup(src_db, exported_db)
                manifest = self.store.publish_snapshot(
                    repo_id=rid,
                    commit_sha=resolved_sha,
                    schema_version=schema_ver,
                    embedding_schema_version=emb_ver,
                    uncompressed_db_path=exported_db,
                    has_embeddings=has_embeddings,
                    max_snapshots=repo.max_snapshots or self.max_snapshots,
                    embedding_warning=embedding_warning,
                    update_latest=is_default_head,
                )
            status.last_error = None
            status.last_built_at = manifest.built_at
            return manifest
        except Exception as exc:
            status.last_error = str(exc)[:300]
            raise
        finally:
            status.rebuilding = False

    async def build_snapshot(
        self,
        repo_id: int,
        *,
        sha: str | None = None,
        branch: str | None = None,
    ) -> SnapshotManifest:
        """Async wrapper serializing per-repo builds off the event loop."""
        lock = self._get_repo_lock(_validate_repo_id(repo_id))
        async with lock:
            return await asyncio.to_thread(self.build_snapshot_sync, repo_id, sha=sha, branch=branch)

    async def enqueue_rebuild(
        self,
        repo_id: int,
        *,
        sha: str | None = None,
        branch: str | None = None,
        wait: bool = False,
    ) -> tuple[Literal["queued", "already_running", "built"], SnapshotManifest | None]:
        """Deduplicated, bounded-queue snapshot rebuild trigger (raises 429 when queue is full)."""
        rid = _validate_repo_id(repo_id)
        repo = self._repos.get(rid)
        if repo is None:
            raise IndexServiceError(f"Unknown repo_id {rid}.", status_code=404, public_message="Repository not found.")
        if not repo.enabled or not repo.index_enabled:
            raise IndexServiceError(
                f"Indexing is disabled for repo_id {rid}.",
                status_code=409,
                public_message="Repository indexing is disabled.",
            )
        safe_branch: str | None = None
        if branch is not None:
            try:
                safe_branch = _validate_branch_name(branch, label="branch")
            except ValueError as exc:
                raise IndexServiceError(str(exc), status_code=400, public_message="Invalid branch name.") from exc

        norm_key = _validate_sha_segment(sha) if sha else f"branch:{safe_branch or repo.default_branch}"
        dedup_key = (rid, norm_key)

        guard = self._get_queue_guard()
        existing_task: asyncio.Task[SnapshotManifest] | None = None
        new_task: asyncio.Task[SnapshotManifest] | None = None
        async with guard:
            existing = self._inflight.get(dedup_key)
            if existing is not None and not existing.done():
                if not wait:
                    return "already_running", None
                existing_task = existing
            else:
                if self._pending_count >= self.max_rebuild_queue:
                    raise IndexServiceError(
                        f"Rebuild queue is full (max_rebuild_queue={self.max_rebuild_queue}).",
                        status_code=429,
                        public_message="Snapshot rebuild queue is full; retry later.",
                    )

                self._pending_count += 1
                self._queued_keys.add(dedup_key)

                async def _runner() -> SnapshotManifest:
                    try:
                        return await self.build_snapshot(rid, sha=sha, branch=safe_branch)
                    finally:
                        async with self._get_queue_guard():
                            self._pending_count = max(0, self._pending_count - 1)
                            self._queued_keys.discard(dedup_key)
                            if self._inflight.get(dedup_key) is new_task:
                                del self._inflight[dedup_key]

                new_task = asyncio.create_task(_runner())
                self._inflight[dedup_key] = new_task

        if existing_task is not None:
            manifest = await existing_task
            return "built", manifest

        assert new_task is not None
        if wait:
            manifest = await new_task
            return "built", manifest
        return "queued", None

    def _ls_remote_head_sha(self, repo: RepoIndexConfig) -> str | None:
        source = repo.resolved_clone_source()
        if not source:
            return None
        try:
            out = self._run_git(
                ["ls-remote", source, f"refs/heads/{repo.default_branch}"],
                repo=repo,
                timeout=30,
            )
        except IndexServiceError as exc:
            _logger.debug("git ls-remote failed for repo %s: %s", repo.slug, exc)
            return None
        for line in out.splitlines():
            parts = line.split()
            if parts and _COMMIT_SHA_RE.fullmatch(parts[0].lower()):
                return parts[0].lower()
        return None

    async def poll_once(self) -> list[int]:
        """Check all enabled repos via git ls-remote and enqueue rebuilds when HEAD advances."""
        triggered: list[int] = []
        for repo in self.list_repos():
            if not repo.enabled or not repo.index_enabled:
                continue
            head_sha = await asyncio.to_thread(self._ls_remote_head_sha, repo)
            if not head_sha:
                continue
            latest = self.store.get_latest_manifest(repo.repo_id)
            if latest is not None and latest.commit_sha == head_sha:
                continue
            with contextlib.suppress(IndexServiceError):
                await self.enqueue_rebuild(repo.repo_id, sha=head_sha)
                triggered.append(repo.repo_id)
        return triggered

    def start_poller(self) -> None:
        """Start background git ls-remote polling loop if poll_interval_seconds > 0."""
        if self._poller_task is not None and not self._poller_task.done():
            return
        if self.poll_interval_seconds <= 0:
            return
        self._stop_event = asyncio.Event()

        async def _loop() -> None:
            assert self._stop_event is not None
            while not self._stop_event.is_set():
                interval = self.poll_interval_seconds
                if interval <= 0:
                    await asyncio.sleep(1.0)
                    continue
                with contextlib.suppress(Exception):
                    await self.poll_once()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=float(interval))

        self._poller_task = asyncio.create_task(_loop())

    async def aclose(self) -> None:
        """Stop background poller and wait briefly for cancellation."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._poller_task is not None:
            self._poller_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._poller_task
            self._poller_task = None
        for task in list(self._inflight.values()):
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._inflight.clear()


__all__ = [
    "DEFAULT_HISTORY_DEPTH",
    "DEFAULT_MAX_REBUILD_QUEUE",
    "DEFAULT_MAX_SNAPSHOTS",
    "DEFAULT_MAX_WORKTREES_PER_REPO",
    "DEFAULT_SNAPSHOT_TIMEOUT_SECONDS",
    "FilesystemSnapshotStore",
    "IndexSnapshotBuilder",
    "RepoIndexConfig",
    "SnapshotManifest",
    "SnapshotStore",
    "default_clone_url_for_repo",
    "load_repos_config_file",
    "validate_clone_url",
    "validate_env_var_ref",
]
