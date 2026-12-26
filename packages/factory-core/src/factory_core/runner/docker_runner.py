"""Hardened local Docker sandbox runner with host-isolated Git diffing and secret-safe env files."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import orjson
from compression import zstd
from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory_core.adapters.acp import parse_acp_usage
from factory_core.adapters.base import AdapterRequest, AdapterResult, AdapterUsage, HarnessAdapter
from factory_core.config.schema import FORBIDDEN_SANDBOX_ENV_KEYS, FORBIDDEN_SANDBOX_ENV_PREFIXES

_logger = logging.getLogger(__name__)
_IMAGE_REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]*\Z")
_RESOURCE_RE = re.compile(r"\A[0-9]+(?:\.[0-9]+)?[kmgKMG]?\Z")
_NETWORK_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_RUN_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_HEX_SHA_RE = re.compile(r"\A[0-9a-fA-F]{40,64}\Z")
_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_ENV_KEY_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_USER_SPEC_RE = re.compile(r"\A[0-9]+(?::[0-9]+)?\Z")
_HOST_GIT_TIMEOUT_SECONDS = 60
_MAX_SNAPSHOT_UNCOMPRESSED_BYTES = 512 * 1024 * 1024

# Defense-in-depth flags preventing host `git` from executing untrusted hooks/fsmonitor/textconv/ext-diff.
_SAFE_GIT_CONFIG_FLAGS: tuple[str, ...] = (
    "--no-replace-objects",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.quotepath=false",
    "-c",
    "diff.external=",
    "-c",
    "diff.mnemonicPrefix=false",
    "-c",
    "diff.noprefix=false",
)


def _minimal_git_env() -> dict[str, str]:
    env: dict[str, str] = {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }
    if "PATH" in os.environ:
        env["PATH"] = os.environ["PATH"]
    return env


def _validate_index_http_url(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("index_service_url must be a valid HTTP(S) URL without control characters.")
    if "@" in cleaned or any(ch in cleaned for ch in ("?", "#", ";", "\\")):
        raise ValueError("index_service_url must not contain credentials, query strings, or fragments.")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("index_service_url must use http:// or https:// with a hostname.")
    return cleaned.rstrip("/")


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DockerRunConfig(_StrictModel):
    """Resource and hardening settings for a local Docker sandbox run."""

    image: str = Field(default="ghcr.io/mchawa/eidos-factory/worker:0.1", min_length=1)
    base_ref: str = Field(default="origin/main", min_length=1)
    cpus: str = Field(default="2", min_length=1)
    memory: str = Field(default="4g", min_length=1)
    pids_limit: int = Field(default=256, ge=16, le=65536)
    network: str = Field(default="bridge", min_length=1)
    docker_binary: str = Field(default="docker", min_length=1)
    tmpfs_size: str = Field(default="512m", min_length=1)
    user: str | None = Field(default=None)
    artifact_dir: Path | None = None
    index_service_url: str | None = Field(default=None)
    index_read_token_env: str = Field(default="INDEX_READ_TOKEN", min_length=1)
    index_repo_id: int | None = Field(default=None, ge=1)

    @field_validator("image")
    @classmethod
    def _validate_image(cls, value: str) -> str:
        if not _IMAGE_REF_RE.match(value):
            raise ValueError(f"Invalid container image reference: '{value}'.")
        return value

    @field_validator("base_ref")
    @classmethod
    def _validate_base_ref(cls, value: str) -> str:
        if value.startswith("-") or "\x00" in value or any(ch.isspace() for ch in value):
            raise ValueError(f"Invalid Git base_ref: '{value}'.")
        return value

    @field_validator("cpus", "memory", "tmpfs_size")
    @classmethod
    def _validate_resource_limit(cls, value: str) -> str:
        if not _RESOURCE_RE.match(value):
            raise ValueError(f"Invalid Docker resource limit: '{value}'.")
        return value

    @field_validator("network")
    @classmethod
    def _validate_network(cls, value: str) -> str:
        lower = value.strip().lower()
        if lower == "host" or lower.startswith("container:") or not _NETWORK_NAME_RE.match(value):
            raise ValueError(f"Forbidden or invalid Docker network mode: '{value}'.")
        return value

    @field_validator("user")
    @classmethod
    def _validate_user(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _USER_SPEC_RE.match(value):
            raise ValueError(f"Invalid numeric Docker --user spec: '{value}'.")
        return value

    @field_validator("index_service_url")
    @classmethod
    def _validate_index_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_index_http_url(value)

    @field_validator("index_read_token_env")
    @classmethod
    def _validate_index_read_token_env(cls, value: str) -> str:
        cleaned = value.strip()
        if not _ENV_KEY_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid index_read_token_env '{value}'.")
        upper = cleaned.upper()
        if (
            upper == "FACTORY_API_TOKEN"
            or upper in FORBIDDEN_SANDBOX_ENV_KEYS
            or upper.startswith(FORBIDDEN_SANDBOX_ENV_PREFIXES)
        ):
            raise ValueError(
                f"Worker sandboxes must never receive control-plane/host secret '{cleaned}'; use INDEX_READ_TOKEN."
            )
        return cleaned


class SandboxRunPlan(_StrictModel):
    """Dry-run execution plan listing sanitized argv and forwarded env key names only."""

    run_id: str
    image: str
    base_ref: str
    docker_command: list[str]
    harness_command: list[str]
    forwarded_env_keys: list[str]


class SandboxRunResult(_StrictModel):
    """Artifacts and status emitted after a sandbox run finishes."""

    run_id: str
    repo_path: str
    base_sha: str
    exit_code: int
    timed_out: bool
    duration_seconds: float = Field(ge=0.0)
    patch_path: str
    patch_sha256: str
    changed_files: list[str]
    stdout_path: str
    stderr_path: str
    receipt_path: str
    docker_command: list[str]
    forwarded_env_keys: list[str]
    usage: AdapterUsage = Field(default_factory=AdapterUsage)


def build_docker_command(
    *,
    run_id: str,
    workspace_dir: Path,
    config: DockerRunConfig,
    env_keys: list[str],
    harness_command: list[str],
    read_only: bool = False,
    interactive: bool = False,
    env_file: Path | None = None,
) -> list[str]:
    """Build hardened docker run argv forwarding environment variables by NAME only (-e KEY) or --env-file.

    Secret values are never embedded in command-line arguments so they cannot leak via
    process listings or logged argv strings (INV-RUNNER-NO-SECRET-VALUES-IN-ARGV).
    """
    if not _RUN_ID_RE.match(run_id):
        raise ValueError(f"Invalid run_id '{run_id}'.")
    for key in env_keys:
        if "=" in key or "\x00" in key or "\n" in key or "\r" in key:
            raise ValueError(f"Environment key '{key}' must not contain '=' (values forbidden in docker argv).")

    mount_src = str(workspace_dir.resolve())
    if "," in mount_src:
        raise ValueError("Workspace path must not contain commas when passed to Docker --mount.")
    mount_spec = f"type=bind,source={mount_src},target=/workspace"
    if read_only:
        mount_spec += ",readonly"

    cmd = [config.docker_binary, "run", "--rm"]
    if interactive:
        cmd.append("-i")
    cmd.extend(
        [
            "--name",
            f"eidos-factory-{run_id}",
            "--read-only",
            "--ipc",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            config.cpus,
            "--memory",
            config.memory,
            "--memory-swap",
            config.memory,
            "--pids-limit",
            str(config.pids_limit),
            "--network",
            config.network,
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,size={config.tmpfs_size}",  # noqa: S108
            "--workdir",
            "/workspace",
            "--mount",
            mount_spec,
        ]
    )
    if config.user is not None:
        cmd.extend(["--user", config.user])
    if env_file is not None:
        cmd.extend(["--env-file", str(env_file)])
    else:
        for key in sorted(set(env_keys)):
            if key in ("PATH", "HOME", "TMPDIR", "LANG", "TERM"):
                continue
            cmd.extend(["-e", key])
    cmd.append(config.image)
    cmd.extend(harness_command)
    return cmd


def _resolve_base_sha(repo_path: Path, base_ref: str) -> str:
    if base_ref.startswith("-") or "\x00" in base_ref:
        raise RuntimeError(f"Unsafe base_ref '{base_ref}'.")
    proc = subprocess.run(
        [
            "git",
            *_SAFE_GIT_CONFIG_FLAGS,
            "-C",
            str(repo_path),
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{base_ref}^{{commit}}",
        ],
        env=_minimal_git_env(),
        capture_output=True,
        text=True,
        shell=False,
        timeout=_HOST_GIT_TIMEOUT_SECONDS,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Cannot resolve base_ref '{base_ref}' in {repo_path}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def prepare_isolated_clone(repo_path: Path, base_sha: str, target_dir: Path) -> None:
    """Create a self-contained detached clone with remotes stripped and local origin/main ref pinned to base_sha."""
    if not _HEX_SHA_RE.match(base_sha):
        raise ValueError(f"base_sha must be a 40-64 character hex commit hash, got '{base_sha}'.")
    env = _minimal_git_env()
    clone_proc = subprocess.run(
        [
            "git",
            *_SAFE_GIT_CONFIG_FLAGS,
            "clone",
            "--no-hardlinks",
            "--quiet",
            str(repo_path.resolve()),
            str(target_dir),
        ],
        env=env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=_HOST_GIT_TIMEOUT_SECONDS,
        check=False,
    )
    if clone_proc.returncode != 0:
        raise RuntimeError(f"Failed to create isolated clone: {clone_proc.stderr.strip()}")
    subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(target_dir), "checkout", "--quiet", "--detach", base_sha],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        shell=False,
        timeout=_HOST_GIT_TIMEOUT_SECONDS,
    )
    subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(target_dir), "remote", "remove", "origin"],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
        timeout=_HOST_GIT_TIMEOUT_SECONDS,
    )
    # Provide a local read-only ref matching `origin/main` without any remote URL/credentials so `eidos drift` works.
    subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(target_dir), "update-ref", "refs/remotes/origin/main", base_sha],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
        timeout=_HOST_GIT_TIMEOUT_SECONDS,
    )


def _rmtree_force(path: Path) -> None:
    """Remove a directory tree safely without following symlinks or modifying permissions outside path."""
    root_path = path.resolve()

    def _onexc(_func: object, target: str, _exc: BaseException) -> None:
        if not os.path.islink(target):
            with contextlib.suppress(OSError):
                os.chmod(target, 0o700)
        parent = Path(target).parent
        if not os.path.islink(parent) and (parent == root_path or parent.is_relative_to(root_path)):
            with contextlib.suppress(OSError):
                os.chmod(parent, 0o700)

    if path.exists():
        shutil.rmtree(path, onexc=_onexc)
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)


def _sync_sandbox_worktree_to_host_clone(sandbox_dir: Path, host_clone_dir: Path) -> None:
    """Mirror non-.git regular files from untrusted sandbox_dir into trusted host_clone_dir, rejecting symlinks/FIFOs.

    Ensures host `git` NEVER inspects a container-writable `.git/` directory, nested `.git`, FIFO/device, or symlink.
    """
    sandbox_root = sandbox_dir.resolve()
    host_root = host_clone_dir.resolve()

    # Remove existing tracked working-tree entries in host_clone_dir while preserving host_clone_dir/.git.
    for entry in list(host_root.iterdir()):
        if entry.name == ".git":
            continue
        if entry.is_symlink() or entry.is_file():
            entry.unlink()
        elif entry.is_dir():
            shutil.rmtree(entry)

    def _on_walk_error(err: OSError) -> None:
        raise RuntimeError(f"Sandbox worktree contains unreadable entry '{err.filename}': {err.strerror}") from err

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)

    # Walk sandbox_dir without following symlinks and copy regular files/directories only.
    for current, dirnames, filenames in os.walk(sandbox_root, topdown=True, followlinks=False, onerror=_on_walk_error):
        current_path = Path(current)
        rel_dir = current_path.relative_to(sandbox_root)
        # Never read container-controlled top-level .git directory; reject nested or case-variant .git directories.
        safe_dirs: list[str] = []
        for dname in dirnames:
            if rel_dir == Path(".") and dname == ".git":
                continue
            rel_sub = (rel_dir / dname).as_posix()
            if rel_sub == "eidos/.cache":
                continue
            if dname.lower() == ".git":
                raise RuntimeError(f"Sandbox created forbidden nested .git directory: '{rel_sub}'.")
            src_dir = current_path / dname
            st = os.lstat(src_dir)
            if stat.S_ISLNK(st.st_mode):
                raise RuntimeError(f"Sandbox created forbidden directory symlink: '{rel_sub}'.")
            if not stat.S_ISDIR(st.st_mode):
                raise RuntimeError(f"Sandbox created non-directory entry: '{rel_sub}'.")
            dst_dir = host_root / rel_dir / dname
            dst_dir.mkdir(parents=True, exist_ok=True)
            safe_dirs.append(dname)
        dirnames[:] = safe_dirs

        for fname in filenames:
            if rel_dir == Path(".") and fname == ".git":
                continue
            rel_file = (rel_dir / fname).as_posix()
            if rel_file == "eidos/.cache" or rel_file.startswith("eidos/.cache/"):
                continue
            if fname.lower() == ".git":
                raise RuntimeError(f"Sandbox created forbidden nested .git entry: '{rel_file}'.")
            src_file = current_path / fname
            st = os.lstat(src_file)
            if stat.S_ISLNK(st.st_mode):
                raise RuntimeError(f"Sandbox created forbidden symlink: '{rel_file}'.")
            if not stat.S_ISREG(st.st_mode):
                raise RuntimeError(f"Sandbox created forbidden non-regular file: '{rel_file}'.")
            dst_file = host_root / rel_dir / fname
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            src_fd = os.open(src_file, open_flags)
            try:
                fstat = os.fstat(src_fd)
                if not stat.S_ISREG(fstat.st_mode):
                    raise RuntimeError(f"Sandbox created forbidden non-regular file: '{rel_file}'.")
                with os.fdopen(src_fd, "rb", closefd=False) as src_fh, dst_file.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, length=65536)
                os.chmod(dst_file, 0o755 if (fstat.st_mode & 0o111) else 0o644)
            finally:
                os.close(src_fd)


def _seed_remote_snapshot_to_workspace(
    workspace_dir: Path,
    *,
    index_service_url: str,
    repo_id: int,
    base_sha: str,
    read_token: str = "",
    timeout_seconds: float = 15.0,
) -> bool:
    """Fail-open pull of a verified read-only index.db snapshot into workspace_dir/eidos/.cache/index.db."""
    base = _validate_index_http_url(index_service_url)
    headers = {"Accept": "application/octet-stream"}
    if read_token:
        headers["Authorization"] = f"Bearer {read_token}"

    for target_sha in (base_sha, "latest"):
        qs = urllib.parse.urlencode({"sha": target_sha, "encoding": "zstd"})
        url = f"{base}/v1/repos/{repo_id}/index-snapshot?{qs}"
        req = urllib.request.Request(url, headers=headers, method="GET")  # noqa: S310 -- validated http(s) URL
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:  # noqa: S310 -- validated http(s) URL
                resp_headers = {str(k).lower(): str(v).strip() for k, v in resp.headers.items()}
                wire_bytes = resp.read(_MAX_SNAPSHOT_UNCOMPRESSED_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and target_sha != "latest":
                continue
            _logger.debug("Fail-open skipping remote snapshot seed (HTTP %s from %s).", exc.code, url)
            return False
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            _logger.debug("Fail-open skipping remote snapshot seed (%s): %s", url, exc)
            return False

        if len(wire_bytes) > _MAX_SNAPSHOT_UNCOMPRESSED_BYTES:
            return False
        expected_wire = resp_headers.get("x-eidos-snapshot-wire-sha256", "").lower()
        if expected_wire and hashlib.sha256(wire_bytes).hexdigest() != expected_wire:
            _logger.warning("Rejecting remote snapshot seed due to wire SHA-256 mismatch.")
            return False
        expected_sha = resp_headers.get("x-eidos-snapshot-sha256", "").lower()
        if not _SHA256_RE.fullmatch(expected_sha):
            return False

        encoding = resp_headers.get("x-eidos-snapshot-encoding", "zstd").lower()
        out = bytearray()
        hasher = hashlib.sha256()
        try:
            if encoding == "zstd":
                with zstd.open(io.BytesIO(wire_bytes), "rb") as stream:
                    while True:
                        chunk = stream.read(262_144)
                        if not chunk:
                            break
                        if len(out) + len(chunk) > _MAX_SNAPSHOT_UNCOMPRESSED_BYTES:
                            return False
                        out.extend(chunk)
                        hasher.update(chunk)
            elif encoding == "gzip":
                with gzip.GzipFile(fileobj=io.BytesIO(wire_bytes), mode="rb") as stream:
                    while True:
                        chunk = stream.read(262_144)
                        if not chunk:
                            break
                        if len(out) + len(chunk) > _MAX_SNAPSHOT_UNCOMPRESSED_BYTES:
                            return False
                        out.extend(chunk)
                        hasher.update(chunk)
            else:
                return False
        except (OSError, EOFError, zlib.error, zstd.ZstdError, ValueError):
            return False

        if hasher.hexdigest() != expected_sha or not bytes(out[:16]).startswith(b"SQLite format 3\x00"):
            _logger.warning("Rejecting remote snapshot seed due to uncompressed SHA-256 or SQLite header mismatch.")
            return False

        cache_dir = workspace_dir / "eidos" / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        target_db = cache_dir / "index.db"
        tmp_db = cache_dir / f".index.db.{os.getpid()}.tmp"
        try:
            tmp_db.write_bytes(bytes(out))
            os.replace(tmp_db, target_db)
            return True
        except OSError:
            with contextlib.suppress(OSError):
                tmp_db.unlink(missing_ok=True)
            return False
    return False


def extract_git_patch(workspace_dir: Path, base_sha: str) -> tuple[str, list[str]]:
    """Capture tracked and newly created changes relative to base_sha using hardened host-safe git flags."""
    if not _HEX_SHA_RE.match(base_sha):
        raise ValueError(f"base_sha must be a 40-64 character hex commit hash, got '{base_sha}'.")
    env = _minimal_git_env()
    subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(workspace_dir), "add", "-N", "--", "."],
        env=env,
        check=True,
        capture_output=True,
        shell=False,
        timeout=_HOST_GIT_TIMEOUT_SECONDS,
    )
    diff_proc = subprocess.run(
        [
            "git",
            *_SAFE_GIT_CONFIG_FLAGS,
            "-C",
            str(workspace_dir),
            "diff",
            "--binary",
            "--no-ext-diff",
            "--no-textconv",
            base_sha,
            "--",
        ],
        env=env,
        check=True,
        capture_output=True,
        shell=False,
        timeout=_HOST_GIT_TIMEOUT_SECONDS,
    )
    names_proc = subprocess.run(
        [
            "git",
            *_SAFE_GIT_CONFIG_FLAGS,
            "-C",
            str(workspace_dir),
            "diff",
            "--name-only",
            "-z",
            "--no-ext-diff",
            "--no-textconv",
            base_sha,
            "--",
        ],
        env=env,
        check=True,
        capture_output=True,
        shell=False,
        timeout=_HOST_GIT_TIMEOUT_SECONDS,
    )
    patch_text = diff_proc.stdout.decode("utf-8", errors="replace")
    raw_names = names_proc.stdout.decode("utf-8", errors="replace")
    changed_files = [item for item in raw_names.split("\x00") if item]
    return patch_text, changed_files


def _redact_secrets_from_log(text: str, secret_values: list[str]) -> str:
    redacted = text
    for val in secret_values:
        if val and len(val) >= 4:
            redacted = redacted.replace(val, "[REDACTED]")
    return redacted


def _write_env_file(path: Path, env_map: Mapping[str, str], keys: list[str]) -> None:
    lines: list[str] = [
        "HOME=/tmp",
        "XDG_CONFIG_HOME=/tmp/xdg-config",
        "XDG_DATA_HOME=/tmp/xdg-data",
        "XDG_STATE_HOME=/tmp/xdg-state",
        "XDG_CACHE_HOME=/tmp/xdg-cache",
        "UV_CACHE_DIR=/tmp/uv-cache",
    ]
    for key in sorted(set(keys)):
        if key in env_map:
            val = env_map[key]
            if "\n" in val or "\r" in val or "\x00" in val:
                raise ValueError(f"Forwarded env value for '{key}' contains forbidden control characters.")
            lines.append(f"{key}={val}")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(("\n".join(lines) + "\n").encode("utf-8"))


class LocalDockerRunner:
    """Runs a HarnessAdapter inside a hardened, ephemeral Docker container over an isolated clone."""

    def __init__(self, adapter: HarnessAdapter, config: DockerRunConfig | None = None) -> None:
        self.adapter = adapter
        self.config = config or DockerRunConfig()

    def _build_index_env(self, host_env: Mapping[str, str]) -> tuple[dict[str, str], str]:
        if not self.config.index_service_url:
            return {}, ""
        index_env: dict[str, str] = {"EIDOS_FACTORY_URL": self.config.index_service_url}
        read_token = str(host_env.get(self.config.index_read_token_env, "")).strip()
        if read_token:
            index_env["EIDOS_FACTORY_INDEX_TOKEN"] = read_token
        return index_env, read_token

    def plan_run(
        self,
        request: AdapterRequest,
        *,
        host_env: Mapping[str, str] | None = None,
        run_id: str | None = None,
    ) -> SandboxRunPlan:
        """Build a dry-run execution plan without invoking Docker or touching Git."""
        effective_host_env = os.environ if host_env is None else host_env
        resolved_run_id = run_id or uuid.uuid4().hex[:12]
        harness_env = dict(self.adapter.build_env(request, effective_host_env))
        index_env, _ = self._build_index_env(effective_host_env)
        harness_env.update(index_env)
        harness_cmd = self.adapter.build_command(request)
        forwarded_keys = sorted(k for k in harness_env if k not in ("PATH", "HOME", "TMPDIR", "LANG", "TERM"))
        docker_cmd = build_docker_command(
            run_id=resolved_run_id,
            workspace_dir=request.workspace,
            config=self.config,
            env_keys=forwarded_keys,
            harness_command=harness_cmd,
            read_only=request.read_only,
            interactive=True,
        )
        return SandboxRunPlan(
            run_id=resolved_run_id,
            image=self.config.image,
            base_ref=self.config.base_ref,
            docker_command=docker_cmd,
            harness_command=harness_cmd,
            forwarded_env_keys=forwarded_keys,
        )

    def run(
        self,
        request: AdapterRequest,
        *,
        host_env: Mapping[str, str] | None = None,
        run_id: str | None = None,
        cancel_event: Any = None,
    ) -> SandboxRunResult:
        """Clone repo at base_ref, execute Dockerized harness, extract patch.diff via host-only git, and clean up."""
        effective_host_env = os.environ if host_env is None else host_env
        resolved_run_id = run_id or uuid.uuid4().hex[:12]
        repo_path = request.workspace.resolve()
        base_sha = _resolve_base_sha(repo_path, self.config.base_ref)

        harness_env = dict(self.adapter.build_env(request, effective_host_env))
        index_env, index_read_token = self._build_index_env(effective_host_env)
        container_env = {**harness_env, **index_env}
        harness_cmd = self.adapter.build_command(request)
        forwarded_keys = sorted(k for k in container_env if k not in ("PATH", "HOME", "TMPDIR", "LANG", "TERM"))
        secret_keys = {request.api_key_env, "GOOGLE_API_KEY", "EIDOS_FACTORY_INDEX_TOKEN"}
        for srv in request.mcp_servers:
            if srv.auth_token_env:
                secret_keys.add(srv.auth_token_env)
        secret_values = [container_env[k] for k in forwarded_keys if k in container_env and k in secret_keys]

        artifact_root = (
            self.config.artifact_dir.resolve()
            if self.config.artifact_dir is not None
            else Path(tempfile.mkdtemp(prefix=f"eidos-factory-artifacts-{resolved_run_id}-"))
        )
        artifact_root.mkdir(parents=True, exist_ok=True)
        os.chmod(artifact_root, 0o700)

        temp_root = Path(tempfile.mkdtemp(prefix=f"eidos-factory-work-{resolved_run_id}-"))
        os.chmod(temp_root, 0o700)
        host_clone_dir = temp_root / "host_git"
        sandbox_ws_dir = temp_root / "workspace"
        env_file_path = temp_root / "container.env"

        start = time.monotonic()
        timed_out = False
        exit_code = 1
        stdout = ""
        stderr = ""
        patch_text = ""
        changed_files: list[str] = []
        docker_cmd: list[str] = []
        usage = AdapterUsage()

        # Host `docker` CLI env receives ONLY docker-client keys—never container extra_env or LLM keys.
        docker_env: dict[str, str] = {}
        for key in ("PATH", "HOME", "TMPDIR", "DOCKER_HOST", "DOCKER_CONFIG"):
            if key in effective_host_env:
                docker_env[key] = effective_host_env[key]

        container_started = False
        container_cleaned = False
        container_name = f"eidos-factory-{resolved_run_id}"

        def _stop_and_remove_container() -> None:
            nonlocal container_cleaned
            if not container_started or container_cleaned:
                return
            for argv in (
                [self.config.docker_binary, "kill", container_name],
                [self.config.docker_binary, "rm", "-f", container_name],
            ):
                subprocess.run(
                    argv,
                    env=docker_env,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=15,
                    check=False,
                )
            container_cleaned = True

        try:
            # Maintain a clean host-owned clone outside the container mount so host git never touches sandbox .git/.
            prepare_isolated_clone(repo_path, base_sha, host_clone_dir)
            shutil.copytree(host_clone_dir, sandbox_ws_dir, symlinks=False)
            if self.config.index_service_url and self.config.index_repo_id is not None:
                _seed_remote_snapshot_to_workspace(
                    sandbox_ws_dir,
                    index_service_url=self.config.index_service_url,
                    repo_id=self.config.index_repo_id,
                    base_sha=base_sha,
                    read_token=index_read_token,
                )
            _write_env_file(env_file_path, container_env, forwarded_keys)

            docker_cmd = build_docker_command(
                run_id=resolved_run_id,
                workspace_dir=sandbox_ws_dir,
                config=self.config,
                env_keys=forwarded_keys,
                harness_command=harness_cmd,
                read_only=request.read_only,
                interactive=True,
                env_file=env_file_path,
            )

            container_started = True
            run_acp_fn = getattr(self.adapter, "run_acp_process", None)
            if not callable(run_acp_fn):
                raise RuntimeError(f"Adapter '{self.adapter.name}' does not support Dockerized ACP stdio mode.")
            acp_res = cast(
                AdapterResult,
                run_acp_fn(
                    request,
                    docker_cmd,
                    docker_env,
                    cwd=temp_root,
                    session_cwd="/workspace",
                    secret_env=container_env,
                    on_timeout=_stop_and_remove_container,
                    cancel_event=cancel_event,
                ),
            )
            exit_code = acp_res.exit_code
            timed_out = acp_res.timed_out
            stdout = acp_res.stdout
            stderr = acp_res.stderr
            usage = acp_res.usage
            if not usage.input_tokens and not usage.output_tokens:
                in_t, out_t = parse_acp_usage(stdout)
                usage = AdapterUsage(input_tokens=in_t, output_tokens=out_t)

            # Always stop and remove the named container BEFORE host worktree sync to close TOCTOU symlink-swap races.
            _stop_and_remove_container()

            if not request.read_only and not timed_out:
                _sync_sandbox_worktree_to_host_clone(sandbox_ws_dir, host_clone_dir)
                patch_text, changed_files = extract_git_patch(host_clone_dir, base_sha)
        finally:
            with contextlib.suppress(Exception):
                _stop_and_remove_container()
            _rmtree_force(temp_root)

        duration = max(0.0, time.monotonic() - start)
        sanitized_stdout = _redact_secrets_from_log(stdout, secret_values)
        sanitized_stderr = _redact_secrets_from_log(stderr, secret_values)

        patch_path = artifact_root / "patch.diff"
        stdout_path = artifact_root / "stdout.log"
        stderr_path = artifact_root / "stderr.log"
        receipt_path = artifact_root / "receipt.json"

        patch_bytes = patch_text.encode("utf-8")
        patch_sha256 = hashlib.sha256(patch_bytes).hexdigest()
        patch_path.write_bytes(patch_bytes)
        stdout_path.write_text(sanitized_stdout, encoding="utf-8")
        stderr_path.write_text(sanitized_stderr, encoding="utf-8")

        result = SandboxRunResult(
            run_id=resolved_run_id,
            repo_path=str(repo_path),
            base_sha=base_sha,
            exit_code=exit_code,
            timed_out=timed_out,
            duration_seconds=duration,
            patch_path=str(patch_path),
            patch_sha256=patch_sha256,
            changed_files=changed_files,
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            receipt_path=str(receipt_path),
            docker_command=docker_cmd,
            forwarded_env_keys=forwarded_keys,
            usage=usage,
        )
        receipt_path.write_bytes(orjson.dumps(result.model_dump(mode="json"), option=orjson.OPT_INDENT_2))
        return result
