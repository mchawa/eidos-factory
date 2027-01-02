"""Hardened Git execution, LRU bare mirror cache, and ephemeral detached worktree checkout."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Collection, Generator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from factory_core.db.types import ForgeCredentialRecord, RepoRecord
from factory_core.security import (
    GitHubAppAuthConfig,
    default_clone_url_for_repo,
    github_api_base_url,
    normalize_github_api_base_url,
    redact_secret,
    redact_secrets,
    resolve_secret_env,
    validate_auth_profile_exclusivity,
    validate_branch_name,
    validate_clone_url,
    validate_forge_credential_profile,
    validate_github_app_config,
    validate_secret_env_ref,
)
from worker_indexer.config.settings import DEFAULT_MAX_MIRROR_DISK_MB
from worker_indexer.services.github_app import GitHubAppAuthError, GitHubAppTokenManager

_logger = logging.getLogger(__name__)

_ALLOWLISTED_ENV_KEYS: tuple[str, ...] = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")
_COMMIT_SHA_RE = re.compile(r"\A[0-9a-fA-F]{7,64}\Z")
_MIRROR_DIR_RE = re.compile(r"\Arepo-([0-9]+)\.git\Z")
_SAFE_JOB_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")

HARDENED_GIT_FLAGS: tuple[str, ...] = (
    "-c",
    "protocol.ext.allow=never",
    "-c",
    "http.followRedirects=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.symlinks=false",
)

DEFAULT_GIT_TIMEOUT_SECONDS = 120


def _kill_process_group(pid: int) -> None:
    """Terminate an entire subprocess session process group safely."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, signal.SIGKILL)


def _is_corrupt_mirror_error(detail: str) -> bool:
    """Return True if git stderr/stdout indicates a corrupt bare mirror, packfile, or stale lockfile."""
    lowered = detail.lower()
    if ".lock" in lowered and any(
        m in lowered for m in ("unable to create", "file exists", "cannot lock", "could not lock")
    ):
        return True
    return any(
        marker in lowered
        for marker in (
            "cannot lock ref",
            "could not lock config file",
            "not a git repository",
            "index-pack failed",
            "inflate returned",
            "bad object",
            "corrupt loose object",
            "corrupt pack",
            "packfile is corrupt",
            "packed object",
            "did not receive expected object",
            "missing blob",
            "missing tree",
            "missing commit",
            "invalid sha1 pointer",
            "unable to read sha1",
            "fatal: bad ref",
            "truncated pack",
        )
    )


class IndexerError(RuntimeError):
    """Base error raised by worker-indexer operations."""


class MirrorCacheError(IndexerError):
    """Raised when Git mirror synchronization, credential validation, or worktree checkout fails."""


@dataclass(frozen=True, slots=True)
class CheckedOutWorktree:
    """Ephemeral detached worktree checked out from a bare mirror."""

    repo_id: int
    mirror_path: Path
    worktree_path: Path
    commit_sha: str
    branch: str
    is_default_head: bool
    evicted_repo_ids: tuple[int, ...] = ()
    is_branch_head: bool = True


def minimal_subprocess_env(
    *,
    host_env: Mapping[str, str] | None = None,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a minimal allowlisted subprocess environment stripping control-plane secrets."""
    source = os.environ if host_env is None else host_env
    env = {key: source[key] for key in _ALLOWLISTED_ENV_KEYS if key in source}
    if extra:
        env.update(extra)
    return env


def validate_commit_sha(sha: str) -> str:
    """Validate and lowercase a Git commit SHA (7..64 hex chars)."""
    cleaned = sha.strip().lower()
    if not _COMMIT_SHA_RE.fullmatch(cleaned):
        raise MirrorCacheError(f"Invalid Git commit SHA: {sha!r}")
    return cleaned


def resolve_repo_clone_source(
    repo: RepoRecord,
    *,
    allow_local_paths: bool = False,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
) -> tuple[str, bool]:
    """Resolve and SSRF-validate the clone source for a repository.

    Returns ``(clone_source, is_local_source)``.
    """
    raw_source = (repo.clone_url or "").strip()
    if not raw_source:
        try:
            derived = default_clone_url_for_repo(repo.forge, repo.slug)
        except ValueError as exc:
            raise MirrorCacheError(f"Repository {repo.id} ({repo.slug}) has invalid slug/forge: {exc}") from exc
        if not derived:
            raise MirrorCacheError(f"Repository {repo.id} ({repo.slug}) has no clone_url configured.")
        raw_source = derived

    try:
        validated = validate_clone_url(
            raw_source,
            forge=repo.forge,
            allow_local_paths=allow_local_paths,
            allow_private_host=allow_private_host,
            allow_loopback=allow_loopback,
        )
    except ValueError as exc:
        raise MirrorCacheError(f"Blocked clone URL for repository {repo.id} ({repo.slug}): {exc}") from exc

    is_local_source = repo.forge == "bare_git" and "://" not in validated
    return validated, is_local_source


def _directory_size_bytes(root: Path) -> int:
    """Compute total regular-file disk usage under root without following symlinks."""
    if not root.exists():
        return 0
    total = 0
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


class MirrorCache:
    """LRU-bounded shallow bare Git mirror cache and ephemeral detached worktree manager."""

    def __init__(
        self,
        work_dir: str | Path,
        *,
        max_mirror_disk_mb: int = DEFAULT_MAX_MIRROR_DISK_MB,
        max_mirror_disk_bytes: int | None = None,
        git_binary: str = "git",
        git_timeout_seconds: int = DEFAULT_GIT_TIMEOUT_SECONDS,
        allowed_secret_envs: Collection[str] | None = None,
        allowed_secret_file_dirs: Sequence[str | Path] | None = None,
        github_app_token_manager: GitHubAppTokenManager | None = None,
        host_env: Mapping[str, str] | None = None,
        allow_local_paths: bool = False,
        allow_private_host: bool = False,
        allow_loopback: bool = False,
    ) -> None:
        if max_mirror_disk_mb < 1:
            raise ValueError("max_mirror_disk_mb must be >= 1.")
        if max_mirror_disk_bytes is not None and max_mirror_disk_bytes < 1:
            raise ValueError("max_mirror_disk_bytes must be >= 1.")
        if git_timeout_seconds < 1:
            raise ValueError("git_timeout_seconds must be >= 1.")

        self.work_dir = Path(work_dir).resolve()
        self.mirrors_dir = self.work_dir / "mirrors"
        self.worktrees_dir = self.work_dir / "worktrees"
        self.tmp_dir = self.work_dir / "tmp"
        self.mirrors_dir.mkdir(parents=True, exist_ok=True)
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

        self.max_mirror_disk_bytes = (
            int(max_mirror_disk_bytes) if max_mirror_disk_bytes is not None else int(max_mirror_disk_mb) * 1024 * 1024
        )
        self.git_binary = git_binary
        self.git_timeout_seconds = int(git_timeout_seconds)
        self.allowed_secret_envs: frozenset[str] | None = (
            frozenset(name.strip().upper() for name in allowed_secret_envs if name.strip())
            if allowed_secret_envs is not None
            else None
        )
        self.allowed_secret_file_dirs: tuple[str, ...] | None = (
            tuple(str(d) for d in allowed_secret_file_dirs) if allowed_secret_file_dirs is not None else None
        )
        self._host_env = host_env
        self.allow_local_paths = bool(allow_local_paths)
        self.allow_private_host = bool(allow_private_host)
        self.allow_loopback = bool(allow_loopback)
        self._owns_token_manager = github_app_token_manager is None
        self.github_app_token_manager = (
            github_app_token_manager
            if github_app_token_manager is not None
            else GitHubAppTokenManager(
                allowed_secret_envs=self.allowed_secret_envs,
                allowed_secret_file_dirs=self.allowed_secret_file_dirs,
                host_env=host_env,
                allow_private_host=self.allow_private_host,
                allow_loopback=self.allow_loopback,
            )
        )

        self._lock = threading.Lock()
        self._repo_thread_locks: dict[int, threading.Lock] = {}
        self._repo_async_locks: dict[tuple[int, int], asyncio.Lock] = {}
        self._lru: OrderedDict[int, Path] = OrderedDict()
        self._in_use: dict[int, int] = {}
        self._sweep_startup_orphans()
        self._scan_existing_mirrors()

    def close(self) -> None:
        """Close the owned GitHubAppTokenManager HTTP pool if constructed internally."""
        if self._owns_token_manager:
            self.github_app_token_manager.close()

    def _repo_thread_lock(self, repo_id: int) -> threading.Lock:
        with self._lock:
            lock = self._repo_thread_locks.get(repo_id)
            if lock is None:
                lock = threading.Lock()
                self._repo_thread_locks[repo_id] = lock
            return lock

    def repo_async_lock(self, repo_id: int) -> asyncio.Lock:
        """Return an in-process per-repo asyncio.Lock serializing mirror sync and worktree checkout."""
        loop_id = id(asyncio.get_running_loop())
        key = (loop_id, int(repo_id))
        with self._lock:
            lock = self._repo_async_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._repo_async_locks[key] = lock
            return lock

    @staticmethod
    def _remove_path_best_effort(path: Path) -> None:
        try:
            if path.is_symlink() or not path.is_dir():
                path.unlink(missing_ok=True)
            else:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass

    def _sweep_startup_orphans(self) -> None:
        """Remove orphan worktrees/, tmp/, and incomplete staging/quarantine mirror dirs left by crashes."""
        for directory in (self.worktrees_dir, self.tmp_dir):
            if not directory.is_dir():
                continue
            for child in list(directory.iterdir()):
                self._remove_path_best_effort(child)

        if self.mirrors_dir.is_dir():
            for child in list(self.mirrors_dir.iterdir()):
                if child.is_symlink():
                    self._remove_path_best_effort(child)
                    continue
                match = _MIRROR_DIR_RE.fullmatch(child.name)
                if match and child.is_dir() and (child / "HEAD").is_file():
                    continue
                # Remove leftover .init-repo-*, .corrupt-repo-*, .evict-repo-*, or partial repo-*.git missing HEAD
                self._remove_path_best_effort(child)

    def _scan_existing_mirrors(self) -> None:
        """Populate LRU order from existing mirrors on disk ordered oldest-mtime first."""
        existing: list[tuple[float, int, Path]] = []
        if not self.mirrors_dir.is_dir():
            return
        for child in self.mirrors_dir.iterdir():
            match = _MIRROR_DIR_RE.fullmatch(child.name)
            if not match or not child.is_dir() or not (child / "HEAD").is_file():
                continue
            repo_id = int(match.group(1))
            try:
                mtime = child.stat().st_mtime
            except OSError:
                mtime = 0.0
            existing.append((mtime, repo_id, child.resolve()))
        existing.sort(key=lambda item: (item[0], item[1]))
        with self._lock:
            for _mtime, repo_id, path in existing:
                self._lru[repo_id] = path

    def mirror_path(self, repo_id: int) -> Path:
        """Return the canonical bare mirror path for repo_id."""
        if isinstance(repo_id, bool) or repo_id < 1:
            raise MirrorCacheError(f"Invalid repo_id: {repo_id!r}")
        candidate = (self.mirrors_dir / f"repo-{repo_id}.git").resolve()
        if not candidate.is_relative_to(self.mirrors_dir):
            raise MirrorCacheError(f"Mirror path escapes mirrors directory for repo_id={repo_id}")
        return candidate

    def total_mirror_disk_bytes(self) -> int:
        """Return total disk usage in bytes across all directories under mirrors_dir."""
        return _directory_size_bytes(self.mirrors_dir)

    def cached_repo_ids(self) -> list[int]:
        """Return cached repository IDs ordered from least-recently-used to most-recently-used."""
        with self._lock:
            return list(self._lru.keys())

    def _pin_repo(self, repo_id: int) -> None:
        with self._lock:
            self._in_use[repo_id] = self._in_use.get(repo_id, 0) + 1

    def _unpin_repo(self, repo_id: int) -> None:
        with self._lock:
            count = self._in_use.get(repo_id, 0)
            if count <= 1:
                self._in_use.pop(repo_id, None)
            else:
                self._in_use[repo_id] = count - 1

    def _touch_mirror(self, repo_id: int, path: Path) -> None:
        with contextlib.suppress(OSError):
            os.utime(path, None)
        with self._lock:
            self._lru[repo_id] = path
            self._lru.move_to_end(repo_id)

    def _quarantine_mirror(self, repo_id: int, mirror: Path) -> None:
        """Atomically move a corrupt bare mirror aside and remove it outside self._lock."""
        with self._lock:
            self._lru.pop(repo_id, None)
        if not mirror.exists() and not mirror.is_symlink():
            return
        quarantine = self.mirrors_dir / f".corrupt-repo-{repo_id}-{secrets.token_hex(4)}"
        try:
            os.replace(mirror, quarantine)
        except OSError:
            self._remove_path_best_effort(mirror)
            return
        self._remove_path_best_effort(quarantine)

    def evict_lru_if_needed(self, *, protect_repo_id: int | None = None) -> list[int]:
        """Evict oldest unused bare mirrors until total mirrors_dir disk usage fits max_mirror_disk_bytes.

        Runs recursive disk measurement and rmtree strictly outside ``self._lock``.
        """
        # 1. Snapshot LRU entries under lock, then scan & measure sizes outside lock.
        with self._lock:
            lru_snapshot = list(self._lru.items())

        discovered_untracked: list[tuple[int, Path]] = []
        extra_bytes = 0
        known_ids = {rid for rid, _p in lru_snapshot}
        if self.mirrors_dir.is_dir():
            try:
                children = list(self.mirrors_dir.iterdir())
            except OSError:
                children = []
            for child in children:
                if child.is_symlink():
                    continue
                match = _MIRROR_DIR_RE.fullmatch(child.name)
                if match and child.is_dir():
                    rid = int(match.group(1))
                    if rid not in known_ids:
                        discovered_untracked.append((rid, child.resolve()))
                        known_ids.add(rid)
                elif not child.name.startswith(".evict-"):
                    if child.is_dir():
                        extra_bytes += _directory_size_bytes(child)
                    else:
                        with contextlib.suppress(OSError):
                            extra_bytes += child.stat(follow_symlinks=False).st_size

        candidate_paths: list[tuple[int, Path]] = [*discovered_untracked, *lru_snapshot]
        sizes: dict[int, int] = {rid: _directory_size_bytes(path) for rid, path in candidate_paths}
        total = extra_bytes + sum(sizes.values())
        if total <= self.max_mirror_disk_bytes:
            if discovered_untracked:
                with self._lock:
                    for rid, path in discovered_untracked:
                        if rid not in self._lru:
                            self._lru[rid] = path
                            self._lru.move_to_end(rid, last=False)
            return []

        # 2. Select victims and atomically detach them under lock; perform recursive rmtree outside lock.
        evicted: list[int] = []
        to_delete: list[tuple[int, Path, int]] = []
        with self._lock:
            for rid, path in discovered_untracked:
                if rid not in self._lru:
                    self._lru[rid] = path
                    self._lru.move_to_end(rid, last=False)

            for rid in list(self._lru.keys()):
                if total <= self.max_mirror_disk_bytes:
                    break
                if rid == protect_repo_id or self._in_use.get(rid, 0) > 0:
                    continue
                path = self._lru.pop(rid)
                mirror_bytes = sizes.get(rid, 0)
                tombstone = self.mirrors_dir / f".evict-repo-{rid}-{secrets.token_hex(4)}"
                try:
                    os.replace(path, tombstone)
                    delete_target = tombstone
                except OSError:
                    delete_target = path
                to_delete.append((rid, delete_target, mirror_bytes))
                total = max(0, total - mirror_bytes)
                evicted.append(rid)

        for rid, delete_target, mirror_bytes in to_delete:
            shutil.rmtree(delete_target, ignore_errors=True)
            _logger.info(
                "Evicted LRU bare mirror for repo_id=%s (%d bytes freed; remaining=%d bytes)",
                rid,
                mirror_bytes,
                total,
            )
        return evicted

    @staticmethod
    def _is_git_auth_failure(detail: str) -> bool:
        """Return True if git stderr/stdout indicates an expired, revoked, or rejected credential."""
        lowered = detail.lower()
        return any(
            marker in lowered
            for marker in (
                "authentication failed",
                "invalid credentials",
                "bad credentials",
                "could not read username",
                "could not read password",
                "terminal prompts disabled",
                "returned error: 401",
                "returned error: 403",
                "http 401",
                "http 403",
            )
        )

    def _resolve_repo_credentials(
        self,
        repo: RepoRecord,
        *,
        remote_fetch: bool,
        is_local_source: bool,
        credential_profile: ForgeCredentialRecord | None = None,
    ) -> tuple[str, GitHubAppAuthConfig | None, str | None, bool]:
        """Resolve PAT or GitHub App installation token from credential_profile or inline repo fields."""
        if not remote_fetch or is_local_source:
            return "", None, None, False

        if repo.credential_profile_id is not None:
            if credential_profile is None or credential_profile.id != repo.credential_profile_id:
                raise MirrorCacheError(
                    f"Credential profile {repo.credential_profile_id} could not be resolved "
                    f"for repo {repo.id} ({repo.slug})."
                )
            try:
                validate_auth_profile_exclusivity(
                    forge=repo.forge,
                    credential_profile_id=repo.credential_profile_id,
                    credential_profile_forge=credential_profile.forge,
                    token_env=repo.token_env,
                    app_id=repo.github_app_id,
                    installation_id=repo.github_app_installation_id,
                    private_key_env=repo.github_app_private_key_env,
                    private_key_file=repo.github_app_private_key_file,
                )
                norm_api_base, norm_token_env, app_config = validate_forge_credential_profile(
                    forge=credential_profile.forge,
                    auth_kind=credential_profile.auth_kind,
                    api_base_url=credential_profile.api_base_url,
                    token_env=credential_profile.token_env,
                    app_id=credential_profile.github_app_id,
                    installation_id=credential_profile.github_app_installation_id,
                    private_key_env=credential_profile.github_app_private_key_env,
                    private_key_file=credential_profile.github_app_private_key_file,
                    allowed_envs=self.allowed_secret_envs,
                    allowed_secret_file_dirs=self.allowed_secret_file_dirs,
                    allow_private_host=self.allow_private_host,
                    allow_loopback=self.allow_loopback,
                )
                if app_config is not None:
                    api_base = (
                        normalize_github_api_base_url(norm_api_base)
                        if norm_api_base
                        else github_api_base_url(
                            repo.clone_url,
                            allow_private_host=self.allow_private_host,
                            allow_loopback=self.allow_loopback,
                        )
                    )
                    token, from_cache = self.github_app_token_manager.get_installation_token(
                        app_config,
                        api_base_url=api_base,
                    )
                    return token, app_config, api_base, from_cache
                assert norm_token_env is not None
                token = resolve_secret_env(
                    norm_token_env,
                    host_env=self._host_env,
                    allowed_envs=self.allowed_secret_envs,
                )
                return token, None, None, False
            except (ValueError, KeyError, GitHubAppAuthError) as exc:
                raise MirrorCacheError(
                    f"Credential profile {credential_profile.id} resolution failed "
                    f"for repo {repo.id} ({repo.slug}): {exc}"
                ) from exc

        has_github_app = any(
            value is not None
            for value in (
                repo.github_app_id,
                repo.github_app_installation_id,
                repo.github_app_private_key_env,
                repo.github_app_private_key_file,
            )
        )
        if has_github_app:
            try:
                app_config = validate_github_app_config(
                    forge=repo.forge,
                    token_env=repo.token_env,
                    app_id=repo.github_app_id,
                    installation_id=repo.github_app_installation_id,
                    private_key_env=repo.github_app_private_key_env,
                    private_key_file=repo.github_app_private_key_file,
                    allowed_envs=self.allowed_secret_envs,
                    allowed_secret_file_dirs=self.allowed_secret_file_dirs,
                )
                assert app_config is not None
                api_base = github_api_base_url(
                    repo.clone_url,
                    allow_private_host=self.allow_private_host,
                    allow_loopback=self.allow_loopback,
                )
                token, from_cache = self.github_app_token_manager.get_installation_token(
                    app_config,
                    api_base_url=api_base,
                )
                return token, app_config, api_base, from_cache
            except (ValueError, GitHubAppAuthError) as exc:
                raise MirrorCacheError(
                    f"GitHub App credential resolution failed for repo {repo.id} ({repo.slug}): {exc}"
                ) from exc

        return self._resolve_repo_token(repo), None, None, False

    def _resolve_repo_token(self, repo: RepoRecord) -> str:
        """Validate token_env against built-in denylist + ALLOWED_SECRET_ENVS and return secret value."""
        raw_ref = (repo.token_env or "").strip()
        if not raw_ref:
            return ""
        try:
            validated_name = validate_secret_env_ref(
                raw_ref,
                label="token_env",
                allowed_envs=self.allowed_secret_envs,
            )
            if not validated_name:
                return ""
            return resolve_secret_env(
                validated_name,
                host_env=self._host_env,
                allowed_envs=self.allowed_secret_envs,
            )
        except (ValueError, KeyError) as exc:
            raise MirrorCacheError(f"Credential resolution failed for repo {repo.id} ({repo.slug}): {exc}") from exc

    def _exec_git_once(
        self,
        args: Sequence[str],
        *,
        repo: RepoRecord,
        secret: str,
        cwd: Path | None = None,
        timeout: int | None = None,
        remote_fetch: bool = False,
        is_local_source: bool = False,
    ) -> tuple[int, str, str]:
        git_flags = list(HARDENED_GIT_FLAGS)
        if remote_fetch and not is_local_source:
            git_flags.extend(["-c", "protocol.file.allow=never"])

        env = minimal_subprocess_env(
            host_env=self._host_env,
            extra={
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
            },
        )
        askpass_tmp: tempfile.TemporaryDirectory[str] | None = None
        effective_timeout = self.git_timeout_seconds if timeout is None else timeout
        proc: subprocess.Popen[str] | None = None

        try:
            if secret:
                askpass_tmp = tempfile.TemporaryDirectory(prefix="eidos-askpass-", dir=self.tmp_dir)
                os.chmod(askpass_tmp.name, stat.S_IRWXU)
                script_path = Path(askpass_tmp.name) / "askpass.sh"
                username = "oauth2" if repo.forge == "gitlab" else "x-access-token"
                script_content = (
                    "#!/bin/sh\n"
                    'case "$1" in\n'
                    f'  *Username*|*username*) printf "%s\\n" "{username}" ;;\n'
                    '  *) printf "%s\\n" "$EIDOS_GIT_ASKPASS_TOKEN" ;;\n'
                    "esac\n"
                )
                fd = os.open(str(script_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRWXU)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(script_content)
                os.chmod(script_path, stat.S_IRWXU)
                env["GIT_ASKPASS"] = str(script_path)
                env["EIDOS_GIT_ASKPASS_TOKEN"] = secret

            proc = subprocess.Popen(
                [self.git_binary, *git_flags, *args],
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                start_new_session=True,
            )
            stdout_text, stderr_text = proc.communicate(timeout=effective_timeout)
            return int(proc.returncode or 0), stdout_text, stderr_text
        except subprocess.TimeoutExpired:
            if proc is not None:
                _kill_process_group(proc.pid)
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    proc.communicate(timeout=5)
            raise MirrorCacheError(f"git {' '.join(args[:3])} timed out after {effective_timeout}s.") from None
        except OSError as exc:
            safe_msg = redact_secret(str(exc), secret)
            raise MirrorCacheError(f"git execution error: {safe_msg}") from exc
        except BaseException:
            if proc is not None and proc.poll() is None:
                _kill_process_group(proc.pid)
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    proc.wait(timeout=5)
            raise
        finally:
            if askpass_tmp is not None:
                with contextlib.suppress(OSError):
                    askpass_tmp.cleanup()

    def run_git(
        self,
        args: Sequence[str],
        *,
        repo: RepoRecord,
        cwd: Path | None = None,
        timeout: int | None = None,
        remote_fetch: bool = False,
        is_local_source: bool = False,
        credential_profile: ForgeCredentialRecord | None = None,
    ) -> str:
        """Execute git with hardened flags, validated ephemeral 0o700 GIT_ASKPASS, and secret redaction."""
        for attempt in range(2):
            secret, app_config, api_base, from_cache = self._resolve_repo_credentials(
                repo,
                remote_fetch=remote_fetch,
                is_local_source=is_local_source,
                credential_profile=credential_profile,
            )
            returncode, stdout_text, stderr_text = self._exec_git_once(
                args,
                repo=repo,
                secret=secret,
                cwd=cwd,
                timeout=timeout,
                remote_fetch=remote_fetch,
                is_local_source=is_local_source,
            )
            if returncode == 0:
                return stdout_text.strip()

            raw_detail = (stderr_text or stdout_text).strip()
            if (
                app_config is not None
                and api_base is not None
                and self._is_git_auth_failure(raw_detail)
                and from_cache
                and attempt == 0
            ):
                self.github_app_token_manager.invalidate(
                    app_config,
                    api_base_url=api_base,
                    expected_token=secret,
                )
                _logger.info(
                    "Cached GitHub App token rejected for repo %s (%s); refreshing and retrying once.",
                    repo.id,
                    repo.slug,
                )
                continue

            detail = redact_secrets(raw_detail, [secret] if secret else ())[:400]
            raise MirrorCacheError(f"git {' '.join(args[:3])} failed (exit {returncode}): {detail}")

        raise MirrorCacheError(f"git {' '.join(args[:3])} failed after credential refresh retry.")

    def ls_remote_heads(
        self,
        repo: RepoRecord,
        *,
        timeout: int = 30,
        credential_profile: ForgeCredentialRecord | None = None,
    ) -> dict[str, str]:
        """Query all remote branch refs via hardened git ls-remote --heads."""
        source, is_local_source = resolve_repo_clone_source(
            repo,
            allow_local_paths=self.allow_local_paths,
            allow_private_host=self.allow_private_host,
            allow_loopback=self.allow_loopback,
        )
        output = self.run_git(
            ["ls-remote", "--heads", "--", source],
            repo=repo,
            timeout=timeout,
            remote_fetch=True,
            is_local_source=is_local_source,
            credential_profile=credential_profile,
        )
        heads: dict[str, str] = {}
        prefix = "refs/heads/"
        for line in output.splitlines():
            parts = line.split("\t", 1)
            if len(parts) != 2 or not parts[1].startswith(prefix):
                continue
            sha = parts[0].strip().lower()
            if not _COMMIT_SHA_RE.fullmatch(sha):
                continue
            raw_branch = parts[1][len(prefix) :]
            try:
                branch_name = validate_branch_name(raw_branch)
            except ValueError:
                continue
            heads[branch_name] = sha
        return heads

    def ls_remote_head(
        self,
        repo: RepoRecord,
        *,
        branch: str | None = None,
        timeout: int = 30,
        credential_profile: ForgeCredentialRecord | None = None,
    ) -> str | None:
        """Query remote branch HEAD commit SHA via hardened git ls-remote."""
        source, is_local_source = resolve_repo_clone_source(
            repo,
            allow_local_paths=self.allow_local_paths,
            allow_private_host=self.allow_private_host,
            allow_loopback=self.allow_loopback,
        )
        try:
            target_branch = validate_branch_name(branch or repo.default_branch)
        except ValueError as exc:
            raise MirrorCacheError(str(exc)) from exc

        expected_ref = f"refs/heads/{target_branch}"
        output = self.run_git(
            ["ls-remote", "--", source, expected_ref],
            repo=repo,
            timeout=timeout,
            remote_fetch=True,
            is_local_source=is_local_source,
            credential_profile=credential_profile,
        )
        for line in output.splitlines():
            parts = line.split("\t", 1)
            if len(parts) == 2 and parts[1] == expected_ref and _COMMIT_SHA_RE.fullmatch(parts[0].strip()):
                return parts[0].strip().lower()
        return None

    @staticmethod
    def _scratch_ref_for_job(job_id: int | str | None) -> str:
        """Build a unique flat scratch ref under refs/eidos/ preventing concurrent job and D/F conflicts."""
        if job_id is not None:
            raw = str(job_id).strip()
            if not _SAFE_JOB_ID_RE.fullmatch(raw):
                raise MirrorCacheError(f"Invalid job_id for scratch ref: {job_id!r}")
            return f"refs/eidos/job-{raw}"
        return f"refs/eidos/job-ephemeral-{secrets.token_hex(6)}"

    def _init_mirror_atomically(self, repo: RepoRecord, mirror: Path, source: str) -> None:
        """Initialize a new bare mirror in a staging dir and atomically rename after adding origin."""
        if mirror.exists() or mirror.is_symlink():
            self._quarantine_mirror(repo.id, mirror)
        staging = Path(tempfile.mkdtemp(prefix=f".init-repo-{repo.id}-", dir=self.mirrors_dir))
        try:
            self.run_git(["init", "--bare", str(staging)], repo=repo)
            self.run_git(["remote", "add", "--", "origin", source], cwd=staging, repo=repo)
            os.replace(staging, mirror)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def sync_mirror(
        self,
        repo: RepoRecord,
        *,
        requested_sha: str | None = None,
        branch: str | None = None,
        history_depth: int = 500,
        credential_profile: ForgeCredentialRecord | None = None,
        job_id: int | str | None = None,
    ) -> tuple[Path, str, bool, list[int]]:
        """Sync shallow bare mirror for repo and resolve target commit SHA + branch-head flag."""
        if isinstance(history_depth, bool) or history_depth < 1:
            raise MirrorCacheError("history_depth must be >= 1.")
        source, is_local_source = resolve_repo_clone_source(
            repo,
            allow_local_paths=self.allow_local_paths,
            allow_private_host=self.allow_private_host,
            allow_loopback=self.allow_loopback,
        )
        try:
            target_branch = validate_branch_name(branch or repo.default_branch)
            validate_branch_name(repo.default_branch)
        except ValueError as exc:
            raise MirrorCacheError(str(exc)) from exc

        mirror = self.mirror_path(repo.id)
        mirror.parent.mkdir(parents=True, exist_ok=True)
        scratch_ref = self._scratch_ref_for_job(job_id)

        self._pin_repo(repo.id)
        try:
            with self._repo_thread_lock(repo.id):
                for attempt in range(2):
                    existed_before = (mirror / "HEAD").is_file()
                    try:
                        if not existed_before:
                            self._init_mirror_atomically(repo, mirror, source)
                        else:
                            self.run_git(["remote", "set-url", "--", "origin", source], cwd=mirror, repo=repo)
                        # Track mirror in LRU immediately so even a failed initial fetch counts toward disk budget.
                        self._touch_mirror(repo.id, mirror)

                        # Fetch into a unique flat per-job scratch ref so concurrent builds or branch replacements
                        # never cause Git D/F conflicts or ref clobbering.
                        refspec = f"+refs/heads/{target_branch}:{scratch_ref}"
                        try:
                            self.run_git(
                                ["fetch", "--depth", str(history_depth), "--no-tags", "--", source, refspec],
                                cwd=mirror,
                                repo=repo,
                                remote_fetch=True,
                                is_local_source=is_local_source,
                                credential_profile=credential_profile,
                            )

                            if requested_sha:
                                safe_req = validate_commit_sha(requested_sha)
                                try:
                                    resolved = self.run_git(
                                        ["rev-parse", "--verify", f"{safe_req}^{{commit}}"], cwd=mirror, repo=repo
                                    )
                                except MirrorCacheError:
                                    self.run_git(
                                        ["fetch", "--depth", "1", "--no-tags", "--", source, safe_req],
                                        cwd=mirror,
                                        repo=repo,
                                        remote_fetch=True,
                                        is_local_source=is_local_source,
                                        credential_profile=credential_profile,
                                    )
                                    resolved = self.run_git(
                                        ["rev-parse", "--verify", f"{safe_req}^{{commit}}"], cwd=mirror, repo=repo
                                    )
                                resolved_sha = validate_commit_sha(resolved)
                                try:
                                    branch_head = validate_commit_sha(
                                        self.run_git(["rev-parse", "--verify", scratch_ref], cwd=mirror, repo=repo)
                                    )
                                    is_branch_head = resolved_sha == branch_head
                                except MirrorCacheError:
                                    is_branch_head = False
                            else:
                                resolved = self.run_git(["rev-parse", "--verify", scratch_ref], cwd=mirror, repo=repo)
                                resolved_sha = validate_commit_sha(resolved)
                                is_branch_head = True
                        finally:
                            if (mirror / "HEAD").is_file():
                                with contextlib.suppress(MirrorCacheError, OSError):
                                    self.run_git(["update-ref", "-d", scratch_ref], cwd=mirror, repo=repo)

                        self._touch_mirror(repo.id, mirror)
                        evicted = self.evict_lru_if_needed(protect_repo_id=repo.id)
                        return mirror, resolved_sha, is_branch_head, evicted
                    except MirrorCacheError as exc:
                        if attempt == 0 and _is_corrupt_mirror_error(str(exc)):
                            _logger.warning(
                                "Corrupt bare mirror or stale lockfile detected for repo_id=%s; quarantining and re-cloning: %s",
                                repo.id,
                                exc,
                            )
                            self._quarantine_mirror(repo.id, mirror)
                            continue
                        if mirror.exists():
                            self._touch_mirror(repo.id, mirror)
                            self.evict_lru_if_needed(protect_repo_id=repo.id)
                        raise
            raise MirrorCacheError(f"Failed to sync bare mirror for repo_id={repo.id}.")
        finally:
            self._unpin_repo(repo.id)

    @contextlib.contextmanager
    def checkout_worktree(self, repo: RepoRecord, mirror: Path, commit_sha: str) -> Generator[Path]:
        """Check out an ephemeral detached worktree and always clean it up on exit."""
        safe_sha = validate_commit_sha(commit_sha)
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        wt_dir = (self.worktrees_dir / f"repo-{repo.id}-{safe_sha[:12]}-{secrets.token_hex(4)}").resolve()
        if not wt_dir.is_relative_to(self.worktrees_dir):
            raise MirrorCacheError("Worktree path escapes worktrees directory.")

        self._pin_repo(repo.id)
        try:
            with self._repo_thread_lock(repo.id):
                try:
                    self.run_git(["worktree", "prune"], cwd=mirror, repo=repo)
                    self.run_git(
                        ["worktree", "add", "--detach", "--force", str(wt_dir), safe_sha],
                        cwd=mirror,
                        repo=repo,
                    )
                except MirrorCacheError as exc:
                    if _is_corrupt_mirror_error(str(exc)):
                        _logger.warning(
                            "Corrupt bare mirror detected during worktree checkout for repo_id=%s; quarantining: %s",
                            repo.id,
                            exc,
                        )
                        self._quarantine_mirror(repo.id, mirror)
                    raise
            yield wt_dir
        finally:
            with self._repo_thread_lock(repo.id):
                with contextlib.suppress(MirrorCacheError, OSError):
                    if (mirror / "HEAD").is_file():
                        self.run_git(["worktree", "remove", "--force", str(wt_dir)], cwd=mirror, repo=repo)
                with contextlib.suppress(OSError):
                    shutil.rmtree(wt_dir, ignore_errors=True)
                with contextlib.suppress(MirrorCacheError, OSError):
                    if (mirror / "HEAD").is_file():
                        self.run_git(["worktree", "prune"], cwd=mirror, repo=repo)
            self._unpin_repo(repo.id)

    @contextlib.contextmanager
    def acquire_worktree(
        self,
        repo: RepoRecord,
        *,
        requested_sha: str | None = None,
        branch: str | None = None,
        history_depth: int = 500,
        credential_profile: ForgeCredentialRecord | None = None,
        job_id: int | str | None = None,
    ) -> Generator[CheckedOutWorktree]:
        """Pin repo mirror, sync shallow mirror, check out ephemeral detached worktree, and clean up in finally."""
        self._pin_repo(repo.id)
        try:
            target_branch = validate_branch_name(branch or repo.default_branch)
            default_branch = validate_branch_name(repo.default_branch)
            mirror, resolved_sha, is_branch_head, evicted = self.sync_mirror(
                repo,
                requested_sha=requested_sha,
                branch=target_branch,
                history_depth=history_depth,
                credential_profile=credential_profile,
                job_id=job_id,
            )
            with self.checkout_worktree(repo, mirror, resolved_sha) as wt_dir:
                yield CheckedOutWorktree(
                    repo_id=repo.id,
                    mirror_path=mirror,
                    worktree_path=wt_dir,
                    commit_sha=resolved_sha,
                    branch=target_branch,
                    is_default_head=is_branch_head and target_branch == default_branch,
                    evicted_repo_ids=tuple(evicted),
                    is_branch_head=is_branch_head,
                )
        finally:
            self._unpin_repo(repo.id)


__all__ = [
    "DEFAULT_GIT_TIMEOUT_SECONDS",
    "DEFAULT_MAX_MIRROR_DISK_MB",
    "HARDENED_GIT_FLAGS",
    "CheckedOutWorktree",
    "IndexerError",
    "MirrorCache",
    "MirrorCacheError",
    "minimal_subprocess_env",
    "resolve_repo_clone_source",
    "validate_commit_sha",
]
