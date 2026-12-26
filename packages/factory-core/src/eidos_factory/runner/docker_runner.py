"""Hardened local Docker sandbox runner with host-isolated Git diffing and secret-safe env files."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Mapping
from pathlib import Path

import orjson
from pydantic import BaseModel, ConfigDict, Field, field_validator

from eidos_factory.adapters.base import AdapterRequest, AdapterUsage, HarnessAdapter
from eidos_factory.adapters.goose import GooseAdapter, parse_goose_usage

_IMAGE_REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]*\Z")
_RESOURCE_RE = re.compile(r"\A[0-9]+(?:\.[0-9]+)?[kmgKMG]?\Z")
_NETWORK_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_RUN_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_HEX_SHA_RE = re.compile(r"\A[0-9a-fA-F]{40,64}\Z")
_USER_SPEC_RE = re.compile(r"\A[0-9]+(?::[0-9]+)?\Z")
_HOST_GIT_TIMEOUT_SECONDS = 60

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
        harness_env = self.adapter.build_env(request, effective_host_env)
        harness_cmd = self.adapter.build_command(request)
        forwarded_keys = sorted(k for k in harness_env if k not in ("PATH", "HOME", "TMPDIR", "LANG", "TERM"))
        docker_cmd = build_docker_command(
            run_id=resolved_run_id,
            workspace_dir=request.workspace,
            config=self.config,
            env_keys=forwarded_keys,
            harness_command=harness_cmd,
            read_only=request.read_only,
            interactive=(request.mode == "acp"),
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
    ) -> SandboxRunResult:
        """Clone repo at base_ref, execute Dockerized harness, extract patch.diff via host-only git, and clean up."""
        effective_host_env = os.environ if host_env is None else host_env
        resolved_run_id = run_id or uuid.uuid4().hex[:12]
        repo_path = request.workspace.resolve()
        base_sha = _resolve_base_sha(repo_path, self.config.base_ref)

        harness_env = self.adapter.build_env(request, effective_host_env)
        harness_cmd = self.adapter.build_command(request)
        forwarded_keys = sorted(k for k in harness_env if k not in ("PATH", "HOME", "TMPDIR", "LANG", "TERM"))
        secret_values = [harness_env[k] for k in forwarded_keys if k in harness_env and k == request.api_key_env]
        if "GOOGLE_API_KEY" in harness_env and harness_env["GOOGLE_API_KEY"] not in secret_values:
            secret_values.append(harness_env["GOOGLE_API_KEY"])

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
            _write_env_file(env_file_path, harness_env, forwarded_keys)

            docker_cmd = build_docker_command(
                run_id=resolved_run_id,
                workspace_dir=sandbox_ws_dir,
                config=self.config,
                env_keys=forwarded_keys,
                harness_command=harness_cmd,
                read_only=request.read_only,
                interactive=(request.mode == "acp"),
                env_file=env_file_path,
            )

            container_started = True
            if request.mode == "acp":
                if not isinstance(self.adapter, GooseAdapter):
                    raise RuntimeError(f"Adapter '{self.adapter.name}' does not support Dockerized ACP stdio mode.")
                acp_res = self.adapter.run_acp_process(
                    request,
                    docker_cmd,
                    docker_env,
                    cwd=temp_root,
                    session_cwd="/workspace",
                    on_timeout=_stop_and_remove_container,
                )
                exit_code = acp_res.exit_code
                timed_out = acp_res.timed_out
                stdout = acp_res.stdout
                stderr = acp_res.stderr
                usage = acp_res.usage
            else:
                try:
                    proc = subprocess.run(
                        docker_cmd,
                        env=docker_env,
                        capture_output=True,
                        timeout=request.timeout_seconds,
                        shell=False,
                        check=False,
                    )
                    exit_code = proc.returncode
                    stdout = proc.stdout.decode("utf-8", errors="replace")
                    stderr = proc.stderr.decode("utf-8", errors="replace")
                    usage = parse_goose_usage(stdout)
                except subprocess.TimeoutExpired as exc:
                    timed_out = True
                    exit_code = 124
                    stdout = (
                        exc.stdout.decode("utf-8", errors="replace")
                        if isinstance(exc.stdout, bytes)
                        else (exc.stdout or "")
                    )
                    stderr = (
                        exc.stderr.decode("utf-8", errors="replace")
                        if isinstance(exc.stderr, bytes)
                        else (exc.stderr or "")
                    )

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
