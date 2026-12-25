"""Out-of-repo holdout scenario verification runner executed in isolated containers (or opt-in host mode)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from eidos_factory.config.schema import is_forbidden_sandbox_env_key

_ALLOWLISTED_ENV_KEYS = ("PATH", "LANG", "TERM")
_FORBIDDEN_HOLDOUT_KEYS = frozenset({"EIDOS_TARGET_WORKSPACE"})
_MAX_SUMMARY_CHARS = 500
_IMAGE_REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]*\Z")
_RESOURCE_RE = re.compile(r"\A[0-9]+(?:\.[0-9]+)?[kmgKMG]?\Z")
_CONTAINER_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


@dataclass(frozen=True, slots=True)
class DockerHoldoutConfig:
    """Hardened container settings for running holdout verification outside the control-plane host."""

    image: str = "ghcr.io/mchawa/eidos-factory/worker:0.1"
    docker_binary: str = "docker"
    cpus: str = "2"
    memory: str = "2g"
    pids_limit: int = 256
    tmpfs_size: str = "512m"


@dataclass(frozen=True, slots=True)
class HoldoutSuiteResult:
    """Outcome of running an external holdout verification suite outside the builder sandbox."""

    passed: bool
    exit_code: int
    timed_out: bool
    duration_seconds: float
    suite_path: str
    summary: str


def _validate_extra_env(extra_env: Mapping[str, str] | None) -> dict[str, str]:
    validated: dict[str, str] = {}
    if not extra_env:
        return validated
    for key, value in extra_env.items():
        if is_forbidden_sandbox_env_key(key, allow_api_key=False, extra_forbidden=_FORBIDDEN_HOLDOUT_KEYS):
            raise ValueError(f"Forbidden or reserved holdout extra_env key: '{key}'.")
        if "\x00" in value or "\n" in value or "\r" in value:
            raise ValueError(f"Invalid control character in holdout extra_env value for '{key}'.")
        validated[key] = value
    return validated


def _build_holdout_env(
    workspace_dir: Path,
    extra_env: Mapping[str, str] | None,
    *,
    isolated_home: Path,
) -> dict[str, str]:
    """Strip ambient forge tokens, DB DSNs, model API keys, and host HOME before running holdout tests."""
    env: dict[str, str] = {}
    for key in _ALLOWLISTED_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["HOME"] = str(isolated_home)
    env["TMPDIR"] = str(isolated_home)
    env.update(_validate_extra_env(extra_env))
    env["EIDOS_TARGET_WORKSPACE"] = str(workspace_dir)
    return env


def build_holdout_docker_command(
    suite_command: Sequence[str],
    *,
    suite_dir: Path,
    workspace_dir: Path,
    docker_config: DockerHoldoutConfig,
    extra_env: Mapping[str, str] | None = None,
    env_file: Path | None = None,
    container_name: str | None = None,
) -> list[str]:
    """Build hardened --network=none --read-only docker run argv for untrusted holdout verification."""
    if not _IMAGE_REF_RE.match(docker_config.image):
        raise ValueError(f"Invalid holdout container image: '{docker_config.image}'.")
    if (
        not _RESOURCE_RE.match(docker_config.cpus)
        or not _RESOURCE_RE.match(docker_config.memory)
        or not _RESOURCE_RE.match(docker_config.tmpfs_size)
    ):
        raise ValueError("Invalid holdout container CPU/memory/tmpfs_size limit.")
    if docker_config.pids_limit < 16 or docker_config.pids_limit > 65536:
        raise ValueError("Invalid holdout pids_limit.")
    if container_name is not None and not _CONTAINER_NAME_RE.match(container_name):
        raise ValueError(f"Invalid holdout container_name: '{container_name}'.")

    suite_src = str(suite_dir.resolve())
    ws_src = str(workspace_dir.resolve())
    if "," in suite_src or "," in ws_src:
        raise ValueError("Holdout suite_dir and workspace_dir must not contain commas for Docker --mount.")

    _validate_extra_env(extra_env)
    cmd = [docker_config.docker_binary, "run", "--rm"]
    if container_name is not None:
        cmd.extend(["--name", container_name])
    cmd.extend(
        [
            "--network",
            "none",
            "--read-only",
            "--ipc",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            docker_config.cpus,
            "--memory",
            docker_config.memory,
            "--memory-swap",
            docker_config.memory,
            "--pids-limit",
            str(docker_config.pids_limit),
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,size={docker_config.tmpfs_size}",  # noqa: S108
            "--mount",
            f"type=bind,source={suite_src},target=/holdout,readonly",
            "--mount",
            f"type=bind,source={ws_src},target=/workspace,readonly",
            "--workdir",
            "/holdout",
            "-e",
            "EIDOS_TARGET_WORKSPACE=/workspace",
            "-e",
            "HOME=/tmp",
            "-e",
            "TMPDIR=/tmp",
        ]
    )
    if env_file is not None:
        cmd.extend(["--env-file", str(env_file)])
    cmd.append(docker_config.image)
    cmd.extend(list(suite_command))
    return cmd


def _format_summary(stdout: str, stderr: str) -> str:
    parts = [part.strip() for part in (stderr, stdout) if part and part.strip()]
    return " | ".join(parts)[:_MAX_SUMMARY_CHARS]


def _run_subprocess_with_pg_cleanup(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_seconds: int,
    on_timeout: Callable[[], None] | None = None,
) -> tuple[int, bool, str, str]:
    proc = subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        start_new_session=True,
    )
    try:
        raw_out, raw_err = proc.communicate(timeout=timeout_seconds)
        return (
            proc.returncode,
            False,
            raw_out.decode("utf-8", errors="replace"),
            raw_err.decode("utf-8", errors="replace"),
        )
    except subprocess.TimeoutExpired:
        if on_timeout is not None:
            with contextlib.suppress(Exception):
                on_timeout()
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        try:
            raw_out, raw_err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            raw_out, raw_err = b"", b""
        return (
            -1,
            True,
            raw_out.decode("utf-8", errors="replace"),
            raw_err.decode("utf-8", errors="replace"),
        )


def run_holdout_suite(
    suite_command: Sequence[str],
    *,
    suite_dir: str | Path,
    workspace_dir: str | Path,
    timeout_seconds: int = 300,
    extra_env: Mapping[str, str] | None = None,
    docker_config: DockerHoldoutConfig | None = None,
    allow_unsafe_host_exec: bool = False,
) -> HoldoutSuiteResult:
    """Run an out-of-repo holdout verification command strictly outside workspace_dir.

    Defaults to hardened Docker isolation (``--network none --read-only --cap-drop ALL``) so
    untrusted candidate code in ``workspace_dir`` cannot execute directly on the control-plane host.
    Pass ``allow_unsafe_host_exec=True`` only in trusted local/unit-test environments.
    """
    if (
        isinstance(suite_command, (str, bytes))
        or not suite_command
        or any(not isinstance(part, str) or not part for part in suite_command)
    ):
        raise ValueError("suite_command must be a non-empty sequence of non-empty strings.")
    if not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool) or timeout_seconds < 1:
        raise ValueError("timeout_seconds must be a positive integer.")

    suite_abs = Path(os.path.normpath(str(Path(suite_dir).absolute())))
    ws_abs = Path(os.path.normpath(str(Path(workspace_dir).absolute())))
    suite_resolved = suite_abs.resolve()
    ws_resolved = ws_abs.resolve()
    if (
        suite_abs == ws_abs
        or suite_abs.is_relative_to(ws_abs)
        or ws_abs.is_relative_to(suite_abs)
        or suite_resolved == ws_resolved
        or suite_resolved.is_relative_to(ws_resolved)
        or ws_resolved.is_relative_to(suite_resolved)
    ):
        raise ValueError("Holdout suite_dir must reside strictly outside workspace_dir (lexically and resolved).")
    if not suite_resolved.is_dir():
        raise ValueError(f"Holdout suite_dir does not exist: '{suite_resolved}'.")

    validated_extra = _validate_extra_env(extra_env)
    started = time.monotonic()
    temp_root = Path(tempfile.mkdtemp(prefix="eidos-holdout-"))
    os.chmod(temp_root, 0o700)
    try:
        if not allow_unsafe_host_exec:
            cfg = docker_config or DockerHoldoutConfig()
            container_name = f"eidos-holdout-{uuid.uuid4().hex[:12]}"
            env_file: Path | None = None
            if validated_extra:
                env_file = temp_root / "holdout.env"
                fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(("\n".join(f"{k}={v}" for k, v in sorted(validated_extra.items())) + "\n").encode("utf-8"))
            cmd = build_holdout_docker_command(
                suite_command,
                suite_dir=suite_resolved,
                workspace_dir=ws_resolved,
                docker_config=cfg,
                extra_env=validated_extra,
                env_file=env_file,
                container_name=container_name,
            )
            docker_env = {
                key: os.environ[key]
                for key in ("PATH", "HOME", "TMPDIR", "DOCKER_HOST", "DOCKER_CONFIG")
                if key in os.environ
            }

            def _kill_holdout_container() -> None:
                for argv in (
                    [cfg.docker_binary, "kill", container_name],
                    [cfg.docker_binary, "rm", "-f", container_name],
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

            try:
                exit_code, timed_out, stdout, stderr = _run_subprocess_with_pg_cleanup(
                    cmd,
                    cwd=temp_root,
                    env=docker_env,
                    timeout_seconds=timeout_seconds,
                    on_timeout=_kill_holdout_container,
                )
            except OSError as exc:
                return HoldoutSuiteResult(
                    passed=False,
                    exit_code=-1,
                    timed_out=False,
                    duration_seconds=max(0.0, time.monotonic() - started),
                    suite_path=str(suite_resolved),
                    summary=f"Holdout container failed to start: {exc}"[:_MAX_SUMMARY_CHARS],
                )
        else:
            isolated_home = temp_root / "home"
            isolated_home.mkdir(mode=0o700)
            env = _build_holdout_env(ws_resolved, validated_extra, isolated_home=isolated_home)
            try:
                exit_code, timed_out, stdout, stderr = _run_subprocess_with_pg_cleanup(
                    suite_command, cwd=suite_resolved, env=env, timeout_seconds=timeout_seconds
                )
            except OSError as exc:
                return HoldoutSuiteResult(
                    passed=False,
                    exit_code=-1,
                    timed_out=False,
                    duration_seconds=max(0.0, time.monotonic() - started),
                    suite_path=str(suite_resolved),
                    summary=f"Holdout command failed to start: {exc}"[:_MAX_SUMMARY_CHARS],
                )
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)

    duration = max(0.0, time.monotonic() - started)
    if timed_out:
        return HoldoutSuiteResult(
            passed=False,
            exit_code=-1,
            timed_out=True,
            duration_seconds=duration,
            suite_path=str(suite_resolved),
            summary=f"Holdout suite timed out after {timeout_seconds}s.",
        )
    return HoldoutSuiteResult(
        passed=(exit_code == 0),
        exit_code=exit_code,
        timed_out=False,
        duration_seconds=duration,
        suite_path=str(suite_resolved),
        summary=_format_summary(stdout, stderr),
    )
