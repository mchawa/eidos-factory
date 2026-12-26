"""Isolated git workspace helpers, sandbox stage runners, and deterministic Eidos CLI verifier."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import orjson

from factory_core.adapters.base import AdapterRequest, HarnessAdapter, McpServerSpec
from factory_core.adapters.goose import GooseAdapter
from factory_core.adapters.registry import get_harness_adapter
from factory_core.contracts.mcp import validate_clone_url
from factory_core.forge_broker.base import FileChange, normalize_repo_file_path
from factory_core.gatekeeper.protected_paths import extract_patch_symlink_paths
from factory_core.runner.docker_runner import (
    _SAFE_GIT_CONFIG_FLAGS,
    DockerRunConfig,
    LocalDockerRunner,
    _minimal_git_env,
)
from factory_core.runner.k8s_runner import K8sRunConfig, KubernetesSandboxRunner
from worker.workflows.archive import DeltaArchiveResult

_SAFE_REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
_SAFE_DELTA_ARG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")


def _minimal_env() -> dict[str, str]:
    """Strip ambient forge tokens, database DSNs, and model API keys from verifier subprocesses."""
    return {key: os.environ[key] for key in _ALLOWLISTED_ENV_KEYS if key in os.environ}


def _write_file_changes_to_clone(clone_dir: Path, changes: Sequence[FileChange]) -> None:
    """Safely apply FileChange entries inside clone_dir, rejecting path traversal and symlinks."""
    root = clone_dir.resolve()
    for change in changes:
        rel = normalize_repo_file_path(change.path)
        if rel == ".git" or rel.startswith(".git/") or "/.git/" in f"/{rel}/":
            raise ValueError(f"Refusing to write into .git metadata path: '{rel}'.")
        parts = rel.split("/")
        cur = root
        for part in parts[:-1]:
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(f"Refusing to traverse symlink directory while applying '{rel}'.")
            cur.mkdir(exist_ok=True)
        target = cur / parts[-1]
        if target.is_symlink():
            raise ValueError(f"Refusing to overwrite symlink target '{rel}'.")
        resolved_parent = cur.resolve()
        if resolved_parent != root and not resolved_parent.is_relative_to(root):
            raise ValueError(f"File change escapes workspace root: '{rel}'.")
        if change.action == "delete":
            if target.exists():
                target.unlink()
        else:
            target.write_text(change.content, encoding="utf-8")
            os.chmod(target, 0o755 if change.executable else 0o644)


def _git_local_commit(clone_dir: Path, message: str, *, git_env: dict[str, str]) -> None:
    add_proc = subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(clone_dir), "add", "-A"],
        env=git_env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=60,
        check=False,
    )
    if add_proc.returncode != 0:
        raise RuntimeError(f"git add failed: {(add_proc.stderr.strip() or add_proc.stdout.strip())[:300]}")
    commit_proc = subprocess.run(
        [
            "git",
            *_SAFE_GIT_CONFIG_FLAGS,
            "-c",
            "user.name=eidos-factory",
            "-c",
            "user.email=factory@eidos.local",
            "-C",
            str(clone_dir),
            "commit",
            "--no-gpg-sign",
            "--quiet",
            "--allow-empty",
            "-m",
            message,
        ],
        env=git_env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=60,
        check=False,
    )
    if commit_proc.returncode != 0:
        raise RuntimeError(f"git commit failed: {(commit_proc.stderr.strip() or commit_proc.stdout.strip())[:300]}")


def _clone_repo_at_ref(repo_path: Path, base_ref: str, *, prefix: str = "eidos-factory-verify-") -> Path:
    """Clone repo_path at base_ref into an isolated temp directory detached at base_sha."""
    if not _SAFE_REF_RE.fullmatch(base_ref) or ".." in base_ref:
        raise ValueError(f"Unsafe base_ref: '{base_ref}'.")
    temp_dir = Path(tempfile.mkdtemp(prefix=prefix))
    clone_dir = temp_dir / "workspace"
    try:
        git_env = _minimal_git_env()
        clone = subprocess.run(
            [
                "git",
                *_SAFE_GIT_CONFIG_FLAGS,
                "clone",
                "--no-hardlinks",
                "--quiet",
                str(repo_path.resolve()),
                str(clone_dir),
            ],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if clone.returncode != 0:
            raise RuntimeError(f"git clone failed: {(clone.stderr.strip() or clone.stdout.strip())[:300]}")
        sha_proc = subprocess.run(
            [
                "git",
                *_SAFE_GIT_CONFIG_FLAGS,
                "-C",
                str(repo_path.resolve()),
                "rev-parse",
                "--verify",
                "--end-of-options",
                f"{base_ref}^{{commit}}",
            ],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if sha_proc.returncode != 0:
            raise RuntimeError(f"Cannot resolve base_ref '{base_ref}'.")
        base_sha = sha_proc.stdout.strip()
        checkout = subprocess.run(
            ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(clone_dir), "checkout", "--quiet", "--detach", base_sha],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=60,
            check=False,
        )
        if checkout.returncode != 0:
            raise RuntimeError(f"git checkout failed: {checkout.stderr.strip()[:300]}")
        return clone_dir
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def _create_seeded_temp_repo(
    repo_path: Path,
    base_ref: str,
    *,
    seed_files: Sequence[FileChange] = (),
    apply_changes: Sequence[FileChange] = (),
    patch_text: str = "",
    prefix: str = "eidos-factory-stage-",
) -> Path:
    """Create an isolated temp clone with optional seeded base commit and staged patch commit at HEAD."""
    clone_dir = _clone_repo_at_ref(repo_path, base_ref, prefix=prefix)
    git_env = _minimal_git_env()
    try:
        mark_proc = subprocess.run(
            [
                "git",
                *_SAFE_GIT_CONFIG_FLAGS,
                "-C",
                str(clone_dir),
                "update-ref",
                "refs/eidos-factory/seed-base",
                "HEAD",
            ],
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=30,
            check=False,
        )
        if mark_proc.returncode != 0:
            raise RuntimeError(f"git update-ref seed-base failed: {mark_proc.stderr.strip()[:300]}")
        if seed_files:
            _write_file_changes_to_clone(clone_dir, seed_files)
            _git_local_commit(clone_dir, "factory: seed Stage 1 base", git_env=git_env)
        if apply_changes:
            _write_file_changes_to_clone(clone_dir, apply_changes)
            _git_local_commit(clone_dir, "factory: apply staged patch", git_env=git_env)
        elif patch_text.strip():
            symlinks = extract_patch_symlink_paths(patch_text)
            if symlinks:
                raise ValueError(f"Patch contains forbidden symlink entries: {', '.join(symlinks)}")
            patch_file = clone_dir.parent / "stage.diff"
            patch_file.write_text(patch_text, encoding="utf-8")
            applied = subprocess.run(
                ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(clone_dir), "apply", "--whitespace=nowarn", str(patch_file)],
                env=git_env,
                capture_output=True,
                text=True,
                shell=False,
                timeout=60,
                check=False,
            )
            if applied.returncode != 0:
                raise RuntimeError(f"git apply failed: {(applied.stderr.strip() or applied.stdout.strip())[:300]}")
            _git_local_commit(clone_dir, "factory: apply staged patch", git_env=git_env)
        return clone_dir
    except Exception:
        shutil.rmtree(clone_dir.parent, ignore_errors=True)
        raise


def _apply_patch_to_temp_clone(repo_path: Path, base_ref: str, patch_text: str) -> Path:
    """Clone repo_path at base_ref into an isolated temp directory and apply patch_text cleanly."""
    clone_dir = _clone_repo_at_ref(repo_path, base_ref, prefix="eidos-factory-verify-")
    try:
        if patch_text.strip():
            symlinks = extract_patch_symlink_paths(patch_text)
            if symlinks:
                raise ValueError(f"Patch contains forbidden symlink entries: {', '.join(symlinks)}")
            patch_file = clone_dir.parent / "patch.diff"
            patch_file.write_text(patch_text, encoding="utf-8")
            applied = subprocess.run(
                ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(clone_dir), "apply", "--whitespace=nowarn", str(patch_file)],
                env=_minimal_git_env(),
                capture_output=True,
                text=True,
                shell=False,
                timeout=60,
                check=False,
            )
            if applied.returncode != 0:
                raise RuntimeError(f"git apply failed: {(applied.stderr.strip() or applied.stdout.strip())[:300]}")
        return clone_dir
    except Exception:
        shutil.rmtree(clone_dir.parent, ignore_errors=True)
        raise


def _extract_file_changes_from_clone(clone_dir: Path) -> tuple[FileChange, ...]:
    """Read modified, added, and deleted workspace entries relative to detached HEAD."""
    status = subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(clone_dir), "status", "--porcelain", "-z", "-uall"],
        env=_minimal_git_env(),
        capture_output=True,
        shell=False,
        timeout=60,
        check=False,
    )
    if status.returncode != 0:
        raise RuntimeError("git status failed while extracting sandbox file changes.")
    changes: list[FileChange] = []
    entries = status.stdout.split(b"\x00")
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if not entry:
            continue
        code = entry[:2].decode("ascii", errors="replace")
        rel_path = entry[3:].decode("utf-8", errors="replace")
        if ("R" in code or "C" in code) and idx < len(entries):
            old_path = entries[idx].decode("utf-8", errors="replace")
            idx += 1
            if "R" in code:
                changes.append(FileChange(path=old_path, content="", action="delete"))
        full = clone_dir / rel_path
        if "D" in code or not full.exists():
            changes.append(FileChange(path=rel_path, content="", action="delete"))
        elif full.is_file() and not full.is_symlink():
            action = "create" if code == "??" or "A" in code else "update"
            try:
                content = full.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                raise RuntimeError(f"Non-UTF-8 or binary file in sandbox patch: '{rel_path}'.") from exc
            executable = bool(full.lstat().st_mode & 0o111)
            changes.append(FileChange(path=rel_path, content=content, action=action, executable=executable))
    return tuple(changes)


@dataclass(frozen=True, slots=True)
class StageRunOutput:
    """Normalized output emitted by a sandboxed harness execution."""

    exit_code: int
    timed_out: bool
    patch_text: str
    stdout: str = ""
    stderr: str = ""
    file_changes: tuple[FileChange, ...] = ()
    delta_path: str | None = None


def clone_remote_repo_isolated(
    clone_url: str,
    base_ref: str = "origin/main",
    *,
    token_env: str | None = None,
    host_env: Mapping[str, str] | None = None,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
    keep_origin: bool = False,
    prefix: str = "eidos-factory-remote-",
) -> Path:
    """Clone a validated remote Git repository into an isolated temp dir with ephemeral GIT_ASKPASS.

    Never embeds credentials in URLs, argv, git config, or sandbox env, disables HTTP redirects,
    and strips origin before returning unless keep_origin=True (control-plane wave merges only).
    """
    validated_url = validate_clone_url(clone_url, allow_private_host=allow_private_host, allow_loopback=allow_loopback)
    if not _SAFE_REF_RE.fullmatch(base_ref) or ".." in base_ref:
        raise ValueError(f"Unsafe base_ref: '{base_ref}'.")
    temp_dir = Path(tempfile.mkdtemp(prefix=prefix))
    clone_dir = temp_dir / "workspace"
    askpass_path: Path | None = None
    git_env = _minimal_git_env()
    try:
        src_env = os.environ if host_env is None else host_env
        token_val = src_env.get(token_env, "").strip() if token_env else ""
        if token_val:
            if "\x00" in token_val or "\n" in token_val or "\r" in token_val:
                raise ValueError(f"Invalid control character in repo token env '{token_env}'.")
            askpass_path = temp_dir / "git-askpass.sh"
            askpass_path.write_text(
                '#!/bin/sh\ncase "$1" in *Username*) printf "x-access-token\\n" ;; *) printf "%s\\n" "$EIDOS_GIT_TOKEN" ;; esac\n',
                encoding="utf-8",
            )
            os.chmod(askpass_path, 0o700)
            git_env["GIT_ASKPASS"] = str(askpass_path)
            git_env["GIT_TERMINAL_PROMPT"] = "0"
            git_env["EIDOS_GIT_TOKEN"] = token_val
        branch = base_ref.removeprefix("refs/remotes/origin/").removeprefix("origin/").removeprefix("refs/heads/")
        clone_cmd = [
            "git",
            *_SAFE_GIT_CONFIG_FLAGS,
            "-c",
            "protocol.ext.allow=never",
            "-c",
            "protocol.file.allow=never",
            "-c",
            "http.followRedirects=false",
            *(("-c", "protocol.http.allow=never") if not allow_loopback else ()),
            "clone",
            "--depth",
            "1",
            "--branch",
            branch,
            "--",
            validated_url,
            str(clone_dir),
        ]
        proc = subprocess.run(
            clone_cmd,
            env=git_env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git clone failed: {(proc.stderr.strip() or proc.stdout.strip())[:300]}")
        if not keep_origin:
            subprocess.run(
                ["git", *_SAFE_GIT_CONFIG_FLAGS, "-C", str(clone_dir), "remote", "remove", "origin"],
                env=_minimal_git_env(),
                capture_output=True,
                text=True,
                shell=False,
                timeout=15,
                check=False,
            )
        return clone_dir
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    finally:
        if askpass_path is not None:
            with contextlib.suppress(OSError):
                askpass_path.unlink()


class SandboxRunnerProtocol(Protocol):
    """Abstraction over Docker/Kubernetes sandbox runners emitting patch artifacts without forge creds."""

    async def run_stage(
        self,
        *,
        role: str,
        prompt: str,
        repo_path: Path,
        base_ref: str,
        provider: str,
        model: str,
        api_key_env: str,
        read_only: bool,
        timeout_seconds: int,
        max_turns: int,
        harness_name: str = "goose",
        allowed_builtins: Sequence[str] = (),
        allowed_tool_kinds: Sequence[str] = (),
        mcp_servers: Sequence[McpServerSpec] = (),
        repo_id: int | None = None,
    ) -> StageRunOutput: ...


class EidosVerifierProtocol(Protocol):
    """Deterministic external Eidos CLI verification and delta-archival seam."""

    def verify_workspace(
        self,
        *,
        repo_path: Path,
        base_ref: str,
        delta_id: str | None = None,
        uncommitted: bool = False,
    ) -> tuple[bool, str]: ...

    def archive_deltas(self, *, repo_path: Path, keep_recent: int) -> DeltaArchiveResult: ...


class LocalDockerSandboxRunner:
    """SandboxRunnerProtocol backed by LocalDockerRunner and HarnessAdapter (Goose by default)."""

    def __init__(
        self,
        *,
        docker_config: DockerRunConfig,
        adapter: HarnessAdapter | None = None,
        runner: LocalDockerRunner | None = None,
    ) -> None:
        self._docker_config = docker_config
        self._adapter = adapter or GooseAdapter()
        self._runner = runner

    def _run_sync(
        self,
        request: AdapterRequest,
        *,
        repo_path: Path,
        base_ref: str,
        read_only: bool,
        harness_name: str = "goose",
        cancel_event: Any = None,
        repo_id: int | None = None,
    ) -> StageRunOutput:
        run_dir: Path | None = None
        if self._runner is None:
            if self._docker_config.artifact_dir is not None:
                run_dir = self._docker_config.artifact_dir / uuid.uuid4().hex
            else:
                run_dir = Path(tempfile.mkdtemp(prefix="eidos-factory-run-"))
            updates: dict[str, Any] = {"base_ref": base_ref, "artifact_dir": run_dir}
            if repo_id is not None:
                updates["index_repo_id"] = repo_id
            cfg = self._docker_config.model_copy(update=updates)
            active_adapter = (
                self._adapter
                if getattr(self._adapter, "name", "") == harness_name
                else get_harness_adapter(harness_name)
            )
            active_runner = LocalDockerRunner(active_adapter, config=cfg)
        else:
            active_runner = self._runner
        try:
            if isinstance(active_runner, LocalDockerRunner):
                result = active_runner.run(request, cancel_event=cancel_event)
            else:
                result = active_runner.run(request)
            patch_file = Path(result.patch_path)
            stdout_file = Path(result.stdout_path)
            stderr_file = Path(result.stderr_path)
            patch_text = patch_file.read_text(encoding="utf-8", errors="replace") if patch_file.is_file() else ""
            stdout = stdout_file.read_text(encoding="utf-8", errors="replace") if stdout_file.is_file() else ""
            stderr = stderr_file.read_text(encoding="utf-8", errors="replace") if stderr_file.is_file() else ""
        finally:
            if run_dir is not None:
                shutil.rmtree(run_dir, ignore_errors=True)
        file_changes: tuple[FileChange, ...] = ()
        if not read_only and not result.timed_out and result.exit_code == 0 and patch_text.strip():
            clone_dir = _apply_patch_to_temp_clone(repo_path, base_ref, patch_text)
            try:
                file_changes = _extract_file_changes_from_clone(clone_dir)
            finally:
                shutil.rmtree(clone_dir.parent, ignore_errors=True)
        return StageRunOutput(
            exit_code=result.exit_code,
            timed_out=result.timed_out,
            patch_text=patch_text,
            stdout=stdout,
            stderr=stderr,
            file_changes=file_changes,
        )

    async def run_stage(
        self,
        *,
        role: str,
        prompt: str,
        repo_path: Path,
        base_ref: str,
        provider: str,
        model: str,
        api_key_env: str,
        read_only: bool,
        timeout_seconds: int,
        max_turns: int,
        harness_name: str = "goose",
        allowed_builtins: Sequence[str] = (),
        allowed_tool_kinds: Sequence[str] = (),
        mcp_servers: Sequence[McpServerSpec] = (),
        repo_id: int | None = None,
    ) -> StageRunOutput:
        request = AdapterRequest(
            prompt=f"[role={role}]\n{prompt}",
            workspace=repo_path,
            provider=provider,
            model=model,
            api_key_env=api_key_env,
            max_turns=max_turns,
            timeout_seconds=timeout_seconds,
            read_only=read_only,
            allowed_builtins=tuple(allowed_builtins),
            allowed_tool_kinds=tuple(allowed_tool_kinds),
            mcp_servers=tuple(mcp_servers),
        )
        import threading

        cancel_event = threading.Event()
        task = asyncio.create_task(
            asyncio.to_thread(
                self._run_sync,
                request,
                repo_path=repo_path,
                base_ref=base_ref,
                read_only=read_only,
                harness_name=harness_name,
                cancel_event=cancel_event,
                repo_id=repo_id,
            )
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel_event.set()
            with contextlib.suppress(BaseException):
                await asyncio.shield(task)
            raise


class KubernetesStageSandboxRunner:
    """SandboxRunnerProtocol backed by KubernetesSandboxRunner (ephemeral hardened batch/v1 Jobs)."""

    def __init__(
        self,
        *,
        k8s_config: K8sRunConfig | None = None,
        adapter: HarnessAdapter | None = None,
        runner: KubernetesSandboxRunner | None = None,
    ) -> None:
        self._k8s_config = k8s_config
        self._adapter = adapter or GooseAdapter()
        self._injected_runner = runner
        if runner is not None:
            self._runner = runner
        else:
            self._runner = KubernetesSandboxRunner(adapter=self._adapter, config=k8s_config)

    async def aclose(self) -> None:
        await self._runner.aclose()

    async def run_stage(
        self,
        *,
        role: str,
        prompt: str,
        repo_path: Path,
        base_ref: str,
        provider: str,
        model: str,
        api_key_env: str,
        read_only: bool,
        timeout_seconds: int,
        max_turns: int,
        harness_name: str = "goose",
        allowed_builtins: Sequence[str] = (),
        allowed_tool_kinds: Sequence[str] = (),
        mcp_servers: Sequence[McpServerSpec] = (),
        repo_id: int | None = None,
    ) -> StageRunOutput:
        request = AdapterRequest(
            prompt=f"[role={role}]\n{prompt}",
            workspace=repo_path,
            provider=provider,
            model=model,
            api_key_env=api_key_env,
            max_turns=max_turns,
            timeout_seconds=timeout_seconds,
            read_only=read_only,
            allowed_builtins=tuple(allowed_builtins),
            allowed_tool_kinds=tuple(allowed_tool_kinds),
            mcp_servers=tuple(mcp_servers),
        )
        active_runner = self._runner
        temp_runner: KubernetesSandboxRunner | None = None
        if self._injected_runner is None and getattr(self._adapter, "name", "") != harness_name:
            per_run_cfg = (
                self._k8s_config.model_copy(update={"index_repo_id": repo_id})
                if self._k8s_config is not None and repo_id is not None
                else self._k8s_config
            )
            temp_runner = KubernetesSandboxRunner(adapter=get_harness_adapter(harness_name), config=per_run_cfg)
            active_runner = temp_runner
        try:
            result = await active_runner.run(request, base_ref=base_ref, index_repo_id=repo_id)
        finally:
            if temp_runner is not None:
                await temp_runner.aclose()
        file_changes: tuple[FileChange, ...] = ()
        if not read_only and not result.timed_out and result.exit_code == 0 and result.patch_text.strip():
            clone_dir = await asyncio.to_thread(_apply_patch_to_temp_clone, repo_path, base_ref, result.patch_text)
            try:
                file_changes = await asyncio.to_thread(_extract_file_changes_from_clone, clone_dir)
            finally:
                await asyncio.to_thread(shutil.rmtree, clone_dir.parent, True)
        return StageRunOutput(
            exit_code=result.exit_code,
            timed_out=result.timed_out,
            patch_text=result.patch_text,
            stdout=result.stdout,
            stderr=result.stderr,
            file_changes=file_changes,
        )


class CliEidosVerifier:
    """Runs deterministic eidos validate/delta/drift/archive commands with shell=False and stripped env."""

    def __init__(
        self,
        *,
        eidos_binary: str = "eidos",
        timeout_seconds: int = 120,
        strict_drift: bool = True,
        fail_on_warnings: bool = False,
    ) -> None:
        if not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool) or timeout_seconds < 1:
            raise ValueError("timeout_seconds must be a positive integer.")
        self._eidos_binary = eidos_binary
        self._timeout_seconds = timeout_seconds
        self._strict_drift = strict_drift
        self._fail_on_warnings = fail_on_warnings

    def _run(self, repo_path: Path, args: Sequence[str]) -> tuple[int, str, str]:
        proc = subprocess.run(
            [self._eidos_binary, *args],
            cwd=repo_path,
            env=_minimal_env(),
            capture_output=True,
            text=True,
            shell=False,
            timeout=self._timeout_seconds,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def verify_workspace(
        self,
        *,
        repo_path: Path,
        base_ref: str,
        delta_id: str | None = None,
        uncommitted: bool = False,
    ) -> tuple[bool, str]:
        if not uncommitted and (not _SAFE_REF_RE.fullmatch(base_ref) or ".." in base_ref):
            return False, f"Unsafe base_ref: '{base_ref}'."
        commands: list[tuple[str, list[str]]] = [("validate", ["validate", "eidos", "--json"])]
        if delta_id is not None:
            if not _SAFE_DELTA_ARG_RE.fullmatch(delta_id):
                return False, f"Unsafe delta_id: '{delta_id}'."
            commands.append(("delta verify", ["delta", "verify", delta_id, "--json"]))
            commands.append(("delta audit", ["delta", "audit", delta_id, "--strict", "--json"]))
        drift_args = ["drift", "--uncommitted"] if uncommitted else ["drift", "--base", base_ref]
        if self._strict_drift:
            drift_args.append("--strict")
        if self._fail_on_warnings:
            drift_args.append("--fail-on-warnings")
        drift_args.append("--json")
        commands.append(("drift", drift_args))
        for label, args in commands:
            try:
                rc, stdout, stderr = self._run(repo_path, args)
            except (subprocess.TimeoutExpired, OSError) as exc:
                return False, f"eidos {label} failed: {exc.__class__.__name__}"
            if rc != 0:
                detail = (stderr.strip() or stdout.strip())[:300]
                return False, f"eidos {label} exited {rc}: {detail}"
        return True, "ok"

    def archive_deltas(self, *, repo_path: Path, keep_recent: int) -> DeltaArchiveResult:
        if not isinstance(keep_recent, int) or isinstance(keep_recent, bool) or keep_recent < 1:
            raise ValueError("keep_recent must be a positive integer.")
        rc, stdout, stderr = self._run(
            repo_path,
            ["delta", "archive", "--keep-recent", str(keep_recent), "--json"],
        )
        if rc != 0:
            raise RuntimeError(f"eidos delta archive exited {rc}: {(stderr.strip() or stdout.strip())[:300]}")
        try:
            payload = orjson.loads(stdout)
        except orjson.JSONDecodeError as exc:
            raise RuntimeError("eidos delta archive returned invalid JSON.") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("deltas"), dict):
            raise RuntimeError("eidos delta archive returned unexpected JSON shape.")
        count = payload["deltas"].get("archived_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise RuntimeError("eidos delta archive missing valid integer deltas.archived_count.")
        return DeltaArchiveResult(archived_count=count)
