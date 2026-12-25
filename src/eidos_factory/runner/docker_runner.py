"""Hardened local Docker sandbox runner with self-contained clone isolation and patch extraction."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Mapping
from pathlib import Path

import orjson
from pydantic import BaseModel, ConfigDict, Field

from eidos_factory.adapters.base import AdapterRequest, AdapterUsage, HarnessAdapter
from eidos_factory.adapters.goose import parse_goose_usage


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DockerRunConfig(_StrictModel):
    """Resource and hardening settings for a local Docker sandbox run."""

    image: str = Field(default="ghcr.io/mchawa/eidos/eidos:1", min_length=1)
    base_ref: str = Field(default="origin/main", min_length=1)
    cpus: str = Field(default="2", min_length=1)
    memory: str = Field(default="4g", min_length=1)
    pids_limit: int = Field(default=256, ge=16, le=65536)
    network: str = Field(default="bridge", min_length=1)
    docker_binary: str = Field(default="docker", min_length=1)
    artifact_dir: Path | None = None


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
) -> list[str]:
    """Build hardened docker run argv forwarding environment variables by NAME only (-e KEY).

    Secret values are never embedded in command-line arguments so they cannot leak via
    process listings or logged argv strings (INV-RUNNER-NO-SECRET-VALUES-IN-ARGV).
    """
    for key in env_keys:
        if "=" in key:
            raise ValueError(f"Environment key '{key}' must not contain '=' (values forbidden in docker argv).")

    cmd = [
        config.docker_binary,
        "run",
        "--rm",
        "--name",
        f"eidos-factory-{run_id}",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--cpus",
        config.cpus,
        "--memory",
        config.memory,
        "--pids-limit",
        str(config.pids_limit),
        "--network",
        config.network,
        "--workdir",
        "/workspace",
        "--volume",
        f"{workspace_dir.resolve()}:/workspace",
    ]
    for key in sorted(set(env_keys)):
        if key in ("PATH", "HOME", "TMPDIR", "LANG", "TERM"):
            continue
        cmd.extend(["-e", key])
    cmd.append(config.image)
    cmd.extend(harness_command)
    return cmd


def _resolve_base_sha(repo_path: Path, base_ref: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--verify", f"{base_ref}^{{commit}}"],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Cannot resolve base_ref '{base_ref}' in {repo_path}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def prepare_isolated_clone(repo_path: Path, base_sha: str, target_dir: Path) -> None:
    """Create a self-contained detached clone with no remotes or credential config."""
    clone_proc = subprocess.run(
        ["git", "clone", "--no-hardlinks", "--quiet", str(repo_path.resolve()), str(target_dir)],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if clone_proc.returncode != 0:
        raise RuntimeError(f"Failed to create isolated clone: {clone_proc.stderr.strip()}")
    subprocess.run(
        ["git", "-C", str(target_dir), "checkout", "--quiet", "--detach", base_sha],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    )
    subprocess.run(
        ["git", "-C", str(target_dir), "remote", "remove", "origin"],
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )


def extract_git_patch(workspace_dir: Path, base_sha: str) -> tuple[str, list[str]]:
    """Capture tracked and newly created (intent-to-add) changes relative to base_sha."""
    subprocess.run(
        ["git", "-C", str(workspace_dir), "add", "-N", "."],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    )
    diff_proc = subprocess.run(
        ["git", "-C", str(workspace_dir), "diff", "--binary", base_sha],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    )
    names_proc = subprocess.run(
        ["git", "-C", str(workspace_dir), "diff", "--name-only", base_sha],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    )
    changed_files = [line.strip() for line in names_proc.stdout.splitlines() if line.strip()]
    return diff_proc.stdout, changed_files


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
        """Clone repo at base_ref, execute Dockerized harness, extract patch.diff, and clean up."""
        effective_host_env = os.environ if host_env is None else host_env
        resolved_run_id = run_id or uuid.uuid4().hex[:12]
        repo_path = request.workspace.resolve()
        base_sha = _resolve_base_sha(repo_path, self.config.base_ref)

        harness_env = self.adapter.build_env(request, effective_host_env)
        harness_cmd = self.adapter.build_command(request)
        forwarded_keys = sorted(k for k in harness_env if k not in ("PATH", "HOME", "TMPDIR", "LANG", "TERM"))

        artifact_root = (
            self.config.artifact_dir.resolve()
            if self.config.artifact_dir is not None
            else Path(tempfile.mkdtemp(prefix=f"eidos-factory-artifacts-{resolved_run_id}-"))
        )
        artifact_root.mkdir(parents=True, exist_ok=True)
        temp_root = Path(tempfile.mkdtemp(prefix=f"eidos-factory-work-{resolved_run_id}-"))
        clone_dir = temp_root / "workspace"

        start = time.monotonic()
        timed_out = False
        exit_code = 1
        stdout = ""
        stderr = ""
        patch_text = ""
        changed_files: list[str] = []
        docker_cmd: list[str] = []

        try:
            prepare_isolated_clone(repo_path, base_sha, clone_dir)
            docker_cmd = build_docker_command(
                run_id=resolved_run_id,
                workspace_dir=clone_dir,
                config=self.config,
                env_keys=forwarded_keys,
                harness_command=harness_cmd,
            )
            docker_env: dict[str, str] = {}
            for key in ("PATH", "HOME", "TMPDIR", "DOCKER_HOST", "DOCKER_CONFIG"):
                if key in effective_host_env:
                    docker_env[key] = effective_host_env[key]
            for key in forwarded_keys:
                if key in harness_env:
                    docker_env[key] = harness_env[key]

            try:
                proc = subprocess.run(
                    docker_cmd,
                    env=docker_env,
                    capture_output=True,
                    text=True,
                    timeout=request.timeout_seconds,
                    shell=False,
                    check=False,
                )
                exit_code = proc.returncode
                stdout = proc.stdout
                stderr = proc.stderr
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
                subprocess.run(
                    [self.config.docker_binary, "kill", f"eidos-factory-{resolved_run_id}"],
                    capture_output=True,
                    text=True,
                    shell=False,
                    check=False,
                )

            patch_text, changed_files = extract_git_patch(clone_dir, base_sha)
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)

        duration = max(0.0, time.monotonic() - start)
        patch_path = artifact_root / "patch.diff"
        stdout_path = artifact_root / "stdout.log"
        stderr_path = artifact_root / "stderr.log"
        receipt_path = artifact_root / "receipt.json"

        patch_bytes = patch_text.encode("utf-8")
        patch_sha256 = hashlib.sha256(patch_bytes).hexdigest()
        patch_path.write_bytes(patch_bytes)
        stdout_path.write_text(stdout, encoding="utf-8")
        stderr_path.write_text(stderr, encoding="utf-8")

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
            usage=parse_goose_usage(stdout),
        )
        receipt_path.write_bytes(orjson.dumps(result.model_dump(mode="json"), option=orjson.OPT_INDENT_2))
        return result
