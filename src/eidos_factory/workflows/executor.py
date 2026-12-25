"""Concrete zero-LLM-SDK StageExecutor with SHA-pinned spec re-hashing and full-payload artifact integrity."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import orjson

from eidos_factory.adapters.base import AdapterRequest, HarnessAdapter
from eidos_factory.adapters.goose import GooseAdapter
from eidos_factory.config.schema import FactoryConfig
from eidos_factory.db.repository import FactoryStateStore
from eidos_factory.forge_broker.base import (
    CodePushRequest,
    CommitStatusReport,
    DraftSpecPRRequest,
    FileChange,
    ForgeBroker,
    PullRequestRef,
    normalize_repo_file_path,
)
from eidos_factory.gatekeeper.contract_hash import DEFAULT_HASH_SECTIONS
from eidos_factory.gatekeeper.holdout import DockerHoldoutConfig, HoldoutSuiteResult, run_holdout_suite
from eidos_factory.gatekeeper.protected_paths import (
    extract_patch_paths,
    extract_patch_symlink_paths,
    find_protected_path_violations,
)
from eidos_factory.gatekeeper.spec_approval import (
    SpecApprovalCheckResult,
    SpecApprovalError,
    compute_delta_contract_hash,
    evaluate_spec_approval,
    extract_delta_mutations,
    parse_spec_delta_frontmatter,
)
from eidos_factory.runner.docker_runner import (
    _SAFE_GIT_CONFIG_FLAGS,
    DockerRunConfig,
    LocalDockerRunner,
    _minimal_git_env,
)
from eidos_factory.runner.k8s_runner import K8sRunConfig, KubernetesSandboxRunner
from eidos_factory.workflows.archive import DeltaArchiveResult
from eidos_factory.workflows.single_pr import (
    BuildVerifyOutcome,
    DraftSpecPlan,
    PublishOutcome,
    ReviewOutcome,
)

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_HEX_SHA_RE = re.compile(r"\A(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
_DELTA_ID_RE = re.compile(r"\Adlt-[a-z0-9][a-z0-9-]*\Z")
_SAFE_REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
_SAFE_DELTA_ARG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")
_MAX_PROMPT_DELTA_CHARS = 8_000
_MAX_PROMPT_DIFF_CHARS = 12_000
_VALID_STAGE1_DELTA_STATUSES: frozenset[str] = frozenset({"proposed", "in_review"})


def _minimal_env() -> dict[str, str]:
    """Strip ambient forge tokens, database DSNs, and model API keys from verifier subprocesses."""
    return {key: os.environ[key] for key in _ALLOWLISTED_ENV_KEYS if key in os.environ}


def _extract_assistant_text_from_goose(parsed: object) -> str | None:
    """Extract final assistant text from a Goose CLI JSON envelope or message event if present."""
    if not isinstance(parsed, dict):
        return None
    for key in ("result", "output", "response"):
        if isinstance(parsed.get(key), str):
            return parsed[key]
    if parsed.get("role") == "assistant":
        content = parsed.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            texts = [
                item["text"]
                for item in content
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
            ]
            if texts:
                return "\n".join(texts)
    message = parsed.get("message")
    if isinstance(message, dict):
        nested = _extract_assistant_text_from_goose(message)
        if nested is not None:
            return nested
    messages = parsed.get("messages")
    if isinstance(messages, list):
        for msg in reversed(messages):
            nested = _extract_assistant_text_from_goose(msg)
            if nested is not None:
                return nested
    return None


def _verdict_from_mapping(parsed: object) -> ReviewOutcome | None:
    if isinstance(parsed, dict) and isinstance(parsed.get("approved"), bool):
        reason = parsed.get("reason", "")
        return ReviewOutcome(approved=parsed["approved"], reason=str(reason)[:300] if reason is not None else "")
    return None


def _verdict_from_text_or_fence(raw_text: str) -> ReviewOutcome | None:
    stripped = raw_text.strip()
    if not stripped:
        return None
    try:
        parsed = orjson.loads(stripped)
        direct = _verdict_from_mapping(parsed)
        if direct is not None:
            return direct
    except orjson.JSONDecodeError:
        pass
    fenced_blocks = _FENCED_JSON_RE.findall(stripped)
    if len(fenced_blocks) == 1:
        try:
            fenced = orjson.loads(fenced_blocks[0].strip())
        except orjson.JSONDecodeError:
            return None
        return _verdict_from_mapping(fenced)
    return None


def _parse_review_verdict(stdout: str) -> ReviewOutcome:
    """Parse strict JSON review verdict (bare, fenced, JSONL stream, or Goose CLI envelope), failing closed."""
    text = stdout.strip()
    if not text:
        return ReviewOutcome(approved=False, reason="Reviewer produced empty output.")

    try:
        parsed = orjson.loads(text)
    except orjson.JSONDecodeError:
        # Try single fenced JSON block first (only when exactly one block exists).
        fenced_verdict = _verdict_from_text_or_fence(text)
        if fenced_verdict is not None:
            return fenced_verdict
        # Fall back to JSONL stream (e.g., Goose CLI streaming JSON output), scanning from the final event backward.
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) > 1:
            parsed_lines: list[object] = []
            for line in lines:
                try:
                    parsed_lines.append(orjson.loads(line))
                except orjson.JSONDecodeError:
                    parsed_lines = []
                    break
            for item in reversed(parsed_lines):
                direct = _verdict_from_mapping(item)
                if direct is not None:
                    return direct
                assistant_text = _extract_assistant_text_from_goose(item)
                if assistant_text is not None:
                    nested_verdict = _verdict_from_text_or_fence(assistant_text)
                    if nested_verdict is not None:
                        return nested_verdict
        return ReviewOutcome(approved=False, reason="Reviewer output was not valid JSON.")

    direct = _verdict_from_mapping(parsed)
    if direct is not None:
        return direct
    nested_text = _extract_assistant_text_from_goose(parsed)
    if nested_text is not None:
        nested_verdict = _verdict_from_text_or_fence(nested_text)
        if nested_verdict is not None:
            return nested_verdict
        return ReviewOutcome(approved=False, reason="Reviewer assistant message was not valid JSON.")
    return ReviewOutcome(approved=False, reason="Reviewer JSON must contain boolean 'approved'.")


def _normalize_spec_id(spec_id: str) -> str:
    slug = spec_id.strip().lower()
    if not _DELTA_ID_RE.fullmatch(slug):
        raise ValueError(f"Unsafe or invalid SpecDelta ID: '{spec_id}'.")
    return slug


def _delta_path_matches_spec_id(path: str, spec_id: str) -> bool:
    slug = _normalize_spec_id(spec_id)
    pattern = re.compile(rf"\Aeidos/deltas/{re.escape(slug)}(?:-[a-z0-9-]+)?\.md\Z")
    return bool(pattern.fullmatch(path))


def _check_unique_file_changes(file_changes: Sequence[FileChange]) -> None:
    seen: set[str] = set()
    for change in file_changes:
        if change.path in seen:
            raise ValueError(f"Duplicate file path in emitted file_changes: '{change.path}'.")
        seen.add(change.path)


def _extract_unique_delta_change(file_changes: Sequence[FileChange], spec_id: str) -> FileChange | None:
    _check_unique_file_changes(file_changes)
    matches = [change for change in file_changes if _delta_path_matches_spec_id(change.path, spec_id)]
    if not matches:
        return None
    if len(matches) > 1:
        raise ValueError(f"Multiple SpecDelta files matched '{spec_id}': {[m.path for m in matches]}")
    delta_change = matches[0]
    if delta_change.action == "delete":
        raise ValueError(f"SpecDelta '{delta_change.path}' must not be deleted.")
    return delta_change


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
    ) -> StageRunOutput:
        run_dir: Path | None = None
        if self._runner is None:
            if self._docker_config.artifact_dir is not None:
                run_dir = self._docker_config.artifact_dir / uuid.uuid4().hex
            else:
                run_dir = Path(tempfile.mkdtemp(prefix="eidos-factory-run-"))
            cfg = self._docker_config.model_copy(update={"base_ref": base_ref, "artifact_dir": run_dir})
            active_runner = LocalDockerRunner(self._adapter, config=cfg)
        else:
            active_runner = self._runner
        try:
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
        )
        return await asyncio.to_thread(
            self._run_sync,
            request,
            repo_path=repo_path,
            base_ref=base_ref,
            read_only=read_only,
        )


class KubernetesStageSandboxRunner:
    """SandboxRunnerProtocol backed by KubernetesSandboxRunner (ephemeral hardened batch/v1 Jobs)."""

    def __init__(
        self,
        *,
        k8s_config: K8sRunConfig | None = None,
        adapter: HarnessAdapter | None = None,
        runner: KubernetesSandboxRunner | None = None,
    ) -> None:
        if runner is not None:
            self._runner = runner
        else:
            self._runner = KubernetesSandboxRunner(adapter=adapter or GooseAdapter(), config=k8s_config)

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
        )
        result = await self._runner.run(request, base_ref=base_ref)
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


def compute_artifact_digest(
    *,
    patch_text: str,
    file_changes: Sequence[FileChange],
    repo_id: int,
    ticket_id: int,
    pr_number: int | None,
    branch: str,
    base_head_sha: str,
    spec_id: str | None,
    delta_path: str | None,
    spec_verified: bool,
) -> str:
    """Hash canonical UTF-8 JSON over every immutable patch, file-change, and routing field."""
    canonical = orjson.dumps(
        {
            "base_head_sha": base_head_sha,
            "branch": branch,
            "delta_path": delta_path,
            "file_changes": [change.model_dump() for change in file_changes],
            "patch_text": patch_text,
            "pr_number": pr_number,
            "repo_id": repo_id,
            "spec_id": spec_id,
            "spec_verified": spec_verified,
            "ticket_id": ticket_id,
        },
        option=orjson.OPT_SORT_KEYS,
    )
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True, slots=True)
class StagedPatchArtifact:
    """Immutable verified build artifact staged between build_and_verify and publish_and_mark_ready."""

    patch_sha256: str
    patch_text: str
    file_changes: tuple[FileChange, ...]
    repo_id: int
    ticket_id: int
    pr_number: int | None
    branch: str
    base_head_sha: str
    spec_id: str | None = None
    delta_path: str | None = None
    spec_verified: bool = False


def _serialize_artifact_payload(artifact: StagedPatchArtifact, actual_digest: str) -> dict[str, Any]:
    return {
        "patch_sha256": actual_digest,
        "patch_text": artifact.patch_text,
        "file_changes": [change.model_dump() for change in artifact.file_changes],
        "repo_id": artifact.repo_id,
        "ticket_id": artifact.ticket_id,
        "pr_number": artifact.pr_number,
        "branch": artifact.branch,
        "base_head_sha": artifact.base_head_sha,
        "spec_id": artifact.spec_id,
        "delta_path": artifact.delta_path,
        "spec_verified": artifact.spec_verified,
    }


def _deserialize_and_verify_artifact(patch_sha256: str, data: object) -> StagedPatchArtifact:
    if not isinstance(data, dict):
        raise ValueError("Patch artifact payload must be a JSON object.")
    if not isinstance(data.get("spec_verified"), bool):
        raise ValueError("Patch artifact missing boolean 'spec_verified'.")
    raw_repo_id = data.get("repo_id")
    raw_ticket_id = data.get("ticket_id")
    raw_pr_number = data.get("pr_number")
    if type(raw_repo_id) is not int or type(raw_ticket_id) is not int:
        raise ValueError("Patch artifact 'repo_id' and 'ticket_id' must be integers.")
    if raw_pr_number is not None and type(raw_pr_number) is not int:
        raise ValueError("Patch artifact 'pr_number' must be an integer or null.")
    changes = tuple(FileChange.model_validate(item) for item in data.get("file_changes", []))
    _check_unique_file_changes(changes)
    expected = patch_sha256.strip().lower()
    stored_sha = str(data.get("patch_sha256", "")).strip().lower()
    recomputed = compute_artifact_digest(
        patch_text=str(data["patch_text"]),
        file_changes=changes,
        repo_id=raw_repo_id,
        ticket_id=raw_ticket_id,
        pr_number=raw_pr_number,
        branch=str(data["branch"]),
        base_head_sha=str(data["base_head_sha"]),
        spec_id=data.get("spec_id"),
        delta_path=data.get("delta_path"),
        spec_verified=data["spec_verified"],
    )
    if stored_sha != expected or recomputed != expected:
        raise ValueError("Patch artifact integrity check failed: canonical digest mismatch.")
    return StagedPatchArtifact(
        patch_sha256=recomputed,
        patch_text=str(data["patch_text"]),
        file_changes=changes,
        repo_id=raw_repo_id,
        ticket_id=raw_ticket_id,
        pr_number=raw_pr_number,
        branch=str(data["branch"]),
        base_head_sha=str(data["base_head_sha"]),
        spec_id=data.get("spec_id"),
        delta_path=data.get("delta_path"),
        spec_verified=data["spec_verified"],
    )


class PatchArtifactStoreProtocol(Protocol):
    """Async contract for staging verified patches and review verdicts across multi-pod workers."""

    async def asave(self, artifact: StagedPatchArtifact) -> str: ...

    async def aload(self, patch_sha256: str) -> StagedPatchArtifact: ...

    async def asave_review(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        approved: bool,
        reason: str,
    ) -> None: ...

    async def aload_review(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
    ) -> bool: ...


class PatchArtifactStore:
    """Write-once filesystem artifact store with canonical full-payload SHA-256 integrity."""

    def __init__(self, root_dir: str | Path) -> None:
        self._root = Path(root_dir).resolve()
        self._root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            os.chmod(self._root, 0o700)

    def _artifact_path(self, patch_sha256: str, *, suffix: str = ".json") -> Path:
        digest = patch_sha256.strip().lower()
        if not _HEX64_RE.fullmatch(digest):
            raise ValueError("patch_sha256 must be a 64-character lowercase SHA-256 hex digest.")
        return self._root / f"{digest}{suffix}"

    def _atomic_write_json(self, target: Path, payload: dict[str, object]) -> None:
        encoded = orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)
        fd, tmp_name = tempfile.mkstemp(prefix=".patch-", suffix=".tmp", dir=self._root)
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def save(self, artifact: StagedPatchArtifact) -> str:
        actual = compute_artifact_digest(
            patch_text=artifact.patch_text,
            file_changes=artifact.file_changes,
            repo_id=artifact.repo_id,
            ticket_id=artifact.ticket_id,
            pr_number=artifact.pr_number,
            branch=artifact.branch,
            base_head_sha=artifact.base_head_sha,
            spec_id=artifact.spec_id,
            delta_path=artifact.delta_path,
            spec_verified=artifact.spec_verified,
        )
        if actual != artifact.patch_sha256.strip().lower():
            raise ValueError("Staged patch_sha256 does not match canonical artifact digest.")
        target = self._artifact_path(actual)
        if target.exists() or target.is_symlink():
            existing = self.load(actual)
            if existing != artifact:
                raise FileExistsError(f"Artifact digest collision for '{actual}'.")
            return actual
        self._atomic_write_json(target, _serialize_artifact_payload(artifact, actual))
        return actual

    def load(self, patch_sha256: str) -> StagedPatchArtifact:
        target = self._artifact_path(patch_sha256)
        if target.is_symlink() or not target.is_file():
            raise FileNotFoundError(f"Verified patch artifact not found for digest '{patch_sha256}'.")
        data = orjson.loads(target.read_bytes())
        return _deserialize_and_verify_artifact(patch_sha256, data)

    def save_review(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        approved: bool,
        reason: str,
    ) -> None:
        if not isinstance(approved, bool):
            raise ValueError("Review approved flag must be a boolean.")
        target = self._artifact_path(patch_sha256, suffix=".review.json")
        self._atomic_write_json(
            target,
            {
                "patch_sha256": patch_sha256.strip().lower(),
                "repo_id": repo_id,
                "ticket_id": ticket_id,
                "spec_id": spec_id,
                "pr_number": pr_number,
                "approved": approved,
                "reason": reason[:300],
            },
        )

    def load_review(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
    ) -> bool:
        target = self._artifact_path(patch_sha256, suffix=".review.json")
        if target.is_symlink() or not target.is_file():
            return False
        data = orjson.loads(target.read_bytes())
        if not isinstance(data, dict) or not isinstance(data.get("approved"), bool):
            return False
        return (
            data.get("patch_sha256") == patch_sha256.strip().lower()
            and type(data.get("repo_id")) is int
            and data.get("repo_id") == repo_id
            and type(data.get("ticket_id")) is int
            and data.get("ticket_id") == ticket_id
            and data.get("spec_id") == spec_id
            and (
                (pr_number is None and data.get("pr_number") is None)
                or (type(data.get("pr_number")) is int and data.get("pr_number") == pr_number)
            )
            and data["approved"] is True
        )

    def prune_expired(self, *, max_age_seconds: int = 86_400) -> int:
        """Delete staged JSON artifacts older than max_age_seconds; return count removed."""
        if max_age_seconds < 0:
            raise ValueError("max_age_seconds must be >= 0.")
        cutoff = time.time() - max_age_seconds
        removed = 0
        for entry in self._root.iterdir():
            if entry.is_symlink() or not entry.is_file():
                continue
            if not entry.name.endswith(".json"):
                continue
            try:
                if entry.stat().st_mtime <= cutoff:
                    entry.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
        return removed

    def save_draft_delta_path(self, repo_id: int, ticket_id: int, spec_id: str, delta_path: str) -> None:
        slug = _normalize_spec_id(spec_id)
        target = self._root / f"draft-{repo_id}-{ticket_id}-{slug}.json"
        self._atomic_write_json(target, {"delta_path": delta_path})

    def load_draft_delta_path(self, repo_id: int, ticket_id: int, spec_id: str) -> str | None:
        slug = _normalize_spec_id(spec_id)
        target = self._root / f"draft-{repo_id}-{ticket_id}-{slug}.json"
        if target.is_symlink() or not target.is_file():
            return None
        data = orjson.loads(target.read_bytes())
        if isinstance(data, dict) and isinstance(data.get("delta_path"), str):
            delta_path = data["delta_path"]
            if _delta_path_matches_spec_id(delta_path, spec_id):
                return delta_path
        return None

    async def asave(self, artifact: StagedPatchArtifact) -> str:
        return await asyncio.to_thread(self.save, artifact)

    async def aload(self, patch_sha256: str) -> StagedPatchArtifact:
        return await asyncio.to_thread(self.load, patch_sha256)

    async def asave_review(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        approved: bool,
        reason: str,
    ) -> None:
        await asyncio.to_thread(
            lambda: self.save_review(
                patch_sha256,
                repo_id=repo_id,
                ticket_id=ticket_id,
                spec_id=spec_id,
                pr_number=pr_number,
                approved=approved,
                reason=reason,
            )
        )

    async def aload_review(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
    ) -> bool:
        return await asyncio.to_thread(
            lambda: self.load_review(
                patch_sha256,
                repo_id=repo_id,
                ticket_id=ticket_id,
                spec_id=spec_id,
                pr_number=pr_number,
            )
        )


FilesystemPatchArtifactStore = PatchArtifactStore


class PostgresPatchArtifactStore:
    """Shared PostgreSQL-backed PatchArtifactStoreProtocol safe across multi-pod worker replicas."""

    def __init__(self, state_store: FactoryStateStore) -> None:
        self._store = state_store

    async def asave(self, artifact: StagedPatchArtifact) -> str:
        actual = compute_artifact_digest(
            patch_text=artifact.patch_text,
            file_changes=artifact.file_changes,
            repo_id=artifact.repo_id,
            ticket_id=artifact.ticket_id,
            pr_number=artifact.pr_number,
            branch=artifact.branch,
            base_head_sha=artifact.base_head_sha,
            spec_id=artifact.spec_id,
            delta_path=artifact.delta_path,
            spec_verified=artifact.spec_verified,
        )
        if actual != artifact.patch_sha256.strip().lower():
            raise ValueError("Staged patch_sha256 does not match canonical artifact digest.")
        existing_row = await self._store.load_staged_artifact_row(actual)
        if existing_row is not None:
            existing = _deserialize_and_verify_artifact(actual, existing_row)
            if existing != artifact:
                raise FileExistsError(f"Artifact digest collision for '{actual}'.")
            return actual
        await self._store.save_staged_artifact_row(
            actual,
            repo_id=artifact.repo_id,
            ticket_id=artifact.ticket_id,
            pr_number=artifact.pr_number,
            branch=artifact.branch,
            base_head_sha=artifact.base_head_sha,
            spec_id=artifact.spec_id,
            delta_path=artifact.delta_path,
            spec_verified=artifact.spec_verified,
            payload=_serialize_artifact_payload(artifact, actual),
        )
        return actual

    async def aload(self, patch_sha256: str) -> StagedPatchArtifact:
        digest = patch_sha256.strip().lower()
        if not _HEX64_RE.fullmatch(digest):
            raise ValueError("patch_sha256 must be a 64-character lowercase SHA-256 hex digest.")
        row = await self._store.load_staged_artifact_row(digest)
        if row is None:
            raise FileNotFoundError(f"Verified patch artifact not found for digest '{patch_sha256}'.")
        return _deserialize_and_verify_artifact(digest, row)

    async def asave_review(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        approved: bool,
        reason: str,
    ) -> None:
        if not isinstance(approved, bool):
            raise ValueError("Review approved flag must be a boolean.")
        digest = patch_sha256.strip().lower()
        if not _HEX64_RE.fullmatch(digest):
            raise ValueError("patch_sha256 must be a 64-character lowercase SHA-256 hex digest.")
        await self._store.save_staged_review_row(
            digest,
            repo_id=repo_id,
            ticket_id=ticket_id,
            spec_id=spec_id,
            pr_number=pr_number,
            approved=approved,
            reason=reason[:300],
        )

    async def aload_review(
        self,
        patch_sha256: str,
        *,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
    ) -> bool:
        digest = patch_sha256.strip().lower()
        if not _HEX64_RE.fullmatch(digest):
            raise ValueError("patch_sha256 must be a 64-character lowercase SHA-256 hex digest.")
        return await self._store.load_staged_review_row(
            digest,
            repo_id=repo_id,
            ticket_id=ticket_id,
            spec_id=spec_id,
            pr_number=pr_number,
        )


async def verify_and_fetch_pinned_spec_approval(
    broker: ForgeBroker,
    *,
    pr_ref: PullRequestRef,
    delta_path: str,
    expected_contract_hash: str,
    sections: Sequence[str] = DEFAULT_HASH_SECTIONS,
) -> tuple[SpecApprovalCheckResult, str]:
    """Fetch delta_path strictly at pr_ref.head_sha, verify its contract hash, and return (result, delta_md)."""
    pinned_sha = pr_ref.head_sha.strip()
    if not _HEX_SHA_RE.fullmatch(pinned_sha):
        return (
            SpecApprovalCheckResult(
                approved=False,
                expected_hash=expected_contract_hash.strip().lower(),
                actual_hash=None,
                reason="Draft PR head_sha must be a pinned full commit SHA (40 or 64 hex chars).",
            ),
            "",
        )
    delta_md = await broker.get_file_contents(pinned_sha, delta_path)
    return evaluate_spec_approval(delta_md, expected_contract_hash, sections=sections), delta_md


async def verify_pinned_spec_approval(
    broker: ForgeBroker,
    *,
    pr_ref: PullRequestRef,
    delta_path: str,
    expected_contract_hash: str,
    sections: Sequence[str] = DEFAULT_HASH_SECTIONS,
) -> SpecApprovalCheckResult:
    """Fetch delta_path strictly at pr_ref.head_sha and verify canonical Option 1 contract hash.

    Rejects empty or mutable branch refs; push-time freshness is enforced by
    ForgeBroker.push_and_mark_ready checking live_sha == expected_head_sha.
    """
    result, _ = await verify_and_fetch_pinned_spec_approval(
        broker,
        pr_ref=pr_ref,
        delta_path=delta_path,
        expected_contract_hash=expected_contract_hash,
        sections=sections,
    )
    return result


@dataclass(frozen=True, slots=True)
class HoldoutConfig:
    """Optional external holdout suite executed in an isolated container outside the builder sandbox."""

    command: tuple[str, ...]
    suite_dir: Path
    timeout_seconds: int = 300
    docker_config: DockerHoldoutConfig | None = None
    allow_unsafe_host_exec: bool = False


class IndexBlastRadiusProtocol(Protocol):
    """Minimal async protocol for querying 1-hop Eidos blast-radius dependents."""

    async def aget_blast_radius(self, target: str, *, depth: int = 2) -> dict[str, Any]: ...


def _extract_blast_radius_ids(payload: object) -> list[str]:
    if not isinstance(payload, dict):
        return []
    raw_items: object = None
    for key in ("neighbors", "dependents", "affected", "nodes"):
        candidate = payload.get(key)
        if isinstance(candidate, list):
            raw_items = candidate
            break
    if not isinstance(raw_items, list):
        return []
    out: list[str] = []
    for item in raw_items:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            if item.get("depth") == 0:
                continue
            raw_id = item.get("id") or item.get("entity_id")
            if isinstance(raw_id, str) and raw_id.strip():
                out.append(raw_id.strip())
    return out


class FactoryStageExecutor:
    """Concrete StageExecutor coordinating sandboxes, Gatekeeper checks, holdout tests, DB state, and ForgeBroker."""

    def __init__(
        self,
        *,
        config: FactoryConfig,
        repo_path: str | Path,
        broker: ForgeBroker,
        sandbox_runner: SandboxRunnerProtocol,
        artifact_store: PatchArtifactStoreProtocol,
        eidos_verifier: EidosVerifierProtocol | None = None,
        holdout: HoldoutConfig | None = None,
        reviewer_provider: str | None = None,
        reviewer_model: str | None = None,
        state_store: FactoryStateStore | None = None,
        expected_repo_id: int | None = None,
        index_service: IndexBlastRadiusProtocol | None = None,
    ) -> None:
        self._config = config
        self._repo_path = Path(repo_path)
        self._broker = broker
        self._sandbox_runner = sandbox_runner
        self._artifact_store = artifact_store
        self._eidos_verifier = eidos_verifier or CliEidosVerifier(
            strict_drift=config.x_eidos.strict_drift,
            fail_on_warnings=config.x_eidos.fail_on_warnings,
        )
        self._holdout = holdout
        if reviewer_provider is not None and reviewer_provider not in config.x_eidos.providers:
            raise ValueError(f"Configured reviewer_provider '{reviewer_provider}' is not in x-eidos.providers.")
        self._reviewer_provider = reviewer_provider
        self._reviewer_model = reviewer_model.strip() if reviewer_model is not None else None
        self._state_store = state_store
        self._expected_repo_id = expected_repo_id
        self._index_service = index_service
        self._repo_owner = config.repositories[0].owner
        self._repo_name = config.repositories[0].name
        self._hash_sections = tuple(config.x_eidos.spec_approval.hash_sections)
        self._protected_paths = tuple(config.x_eidos.protected_paths)
        self._status_context = config.x_eidos.spec_approval.status_context
        self._base_ref = config.x_eidos.base_ref

    def _assert_repo_id(self, repo_id: int) -> None:
        if self._expected_repo_id is not None and repo_id != self._expected_repo_id:
            raise ValueError(
                f"Worker is bound to repo_id={self._expected_repo_id}; refusing task for repo_id={repo_id}."
            )

    def _resolve_provider(self, provider: str) -> tuple[str, str]:
        cleaned = provider.strip()
        providers = self._config.x_eidos.providers
        if cleaned not in providers:
            raise ValueError(f"Provider '{provider}' is not configured under x-eidos.providers.")
        return cleaned, providers[cleaned].api_key_env

    def _provider_api_key_env(self, provider: str | None = None) -> tuple[str, str]:
        providers = self._config.x_eidos.providers
        if provider is not None:
            return self._resolve_provider(provider)
        if providers:
            first_name = sorted(providers)[0]
            return first_name, providers[first_name].api_key_env
        raise ValueError("No model provider configured under x-eidos.providers.")

    def _resolve_reviewer_model(self) -> str:
        candidate = (self._reviewer_model or self._config.worker_defaults.model or "").strip()
        if not candidate:
            raise ValueError("Reviewer model must be explicitly configured (reviewer_model or workerDefaults.model).")
        return candidate

    def _check_protected(self, patch_text: str, changes: Sequence[FileChange]) -> list[str]:
        paths = list(extract_patch_paths(patch_text))
        for change in changes:
            if change.path not in paths:
                paths.append(change.path)
        return find_protected_path_violations(paths, self._protected_paths)

    def _load_worker_role_prompt(self, role: str) -> str:
        """Load optional workers/<role>/worker.md body (stripping YAML frontmatter, rejecting symlinks/traversal)."""
        if not re.fullmatch(r"\A[a-z][a-z0-9_-]{0,31}\Z", role):
            return ""
        workers_dir = self._repo_path / "workers"
        if workers_dir.is_symlink() or not workers_dir.is_dir():
            return ""
        repo_root = self._repo_path.resolve()
        workers_root = workers_dir.resolve()
        if workers_root != repo_root / "workers":
            return ""
        role_dir = workers_dir / role
        prompt_path = role_dir / "worker.md"
        if role_dir.is_symlink() or prompt_path.is_symlink() or not prompt_path.is_file():
            return ""
        resolved = prompt_path.resolve()
        if not resolved.is_relative_to(workers_root):
            return ""
        try:
            with resolved.open("rb") as fh:
                raw_bytes = fh.read(65_536)
        except OSError:
            return ""
        text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff")
        text = re.sub(r"\A---[ \t]*\r?\n(?:.*?\r?\n)?---[ \t]*(?:\r?\n|\Z)", "", text, count=1, flags=re.DOTALL)
        return text.strip()[:8192]

    def _compose_stage_prompt(self, role: str, body: str) -> str:
        template = self._load_worker_role_prompt(role)
        if not template:
            return body
        return f"{template}\n\n{body}"

    async def run_exploration_spike(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
    ) -> None:
        self._assert_repo_id(repo_id)
        resolved_provider, api_key_env = self._resolve_provider(provider)
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "triaging")
        prompt_parts = [
            f"Run isolated exploration spike {spec_id} for ticket #{ticket_id} (repo_id={repo_id}): {title}",
        ]
        if body.strip():
            prompt_parts.append(f"\nTicket details:\n{body.strip()[:_MAX_PROMPT_DELTA_CHARS]}")
        output = await self._sandbox_runner.run_stage(
            role="researcher",
            prompt=self._compose_stage_prompt("researcher", "\n".join(prompt_parts)),
            repo_path=self._repo_path,
            base_ref=self._base_ref,
            provider=resolved_provider,
            model=model,
            api_key_env=api_key_env,
            read_only=False,
            timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
            max_turns=self._config.x_eidos.runners.max_turns_per_stage,
        )
        if self._state_store is not None:
            await self._state_store.record_worker_run(
                ticket_id=ticket_id,
                stage="explore",
                provider=resolved_provider,
                model=model,
                harness=self._config.worker_defaults.harness or "goose",
                exit_code=output.exit_code,
            )
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:researcher",
                event_type="exploration_completed",
                payload={"spec_id": spec_id, "exit_code": output.exit_code, "timed_out": output.timed_out},
            )
        if output.timed_out or output.exit_code != 0:
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "failed")
            raise RuntimeError(f"Exploration spike {spec_id} failed (exit={output.exit_code}).")

    async def open_draft_spec_pr(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
    ) -> DraftSpecPlan:
        self._assert_repo_id(repo_id)
        resolved_provider, api_key_env = self._resolve_provider(provider)
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "planning")
        prompt_parts = [
            f"Create Draft SpecDelta {spec_id} (status: in_review) for ticket #{ticket_id}: {title}",
        ]
        if body.strip():
            prompt_parts.append(f"\nTicket details:\n{body.strip()[:_MAX_PROMPT_DELTA_CHARS]}")
        output = await self._sandbox_runner.run_stage(
            role="planner",
            prompt=self._compose_stage_prompt("planner", "\n".join(prompt_parts)),
            repo_path=self._repo_path,
            base_ref=self._base_ref,
            provider=resolved_provider,
            model=model,
            api_key_env=api_key_env,
            read_only=False,
            timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
            max_turns=self._config.x_eidos.runners.max_turns_per_stage,
        )
        if self._state_store is not None:
            await self._state_store.record_worker_run(
                ticket_id=ticket_id,
                stage="plan",
                provider=resolved_provider,
                model=model,
                harness=self._config.worker_defaults.harness or "goose",
                exit_code=output.exit_code,
            )
        if output.timed_out or output.exit_code != 0:
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "failed")
            raise RuntimeError(f"Planner failed for {spec_id} (exit={output.exit_code}).")
        violations = self._check_protected(output.patch_text, output.file_changes)
        if violations:
            raise RuntimeError(f"Planner patch touched protected paths: {violations}")
        delta_change = _extract_unique_delta_change(output.file_changes, spec_id)
        if delta_change is None:
            raise RuntimeError(f"Planner output is missing Draft SpecDelta file for '{spec_id}'.")
        if len(output.file_changes) != 1:
            raise RuntimeError("Stage 1 Draft Spec PR must contain only the single SpecDelta file (no code changes).")
        contract_hash = compute_delta_contract_hash(delta_change.content, sections=self._hash_sections)
        frontmatter = parse_spec_delta_frontmatter(delta_change.content)
        fm_id = str(frontmatter.get("id", "")).strip().upper()
        if fm_id != spec_id.strip().upper():
            raise RuntimeError(f"Stage 1 SpecDelta frontmatter id '{fm_id}' does not match allocated '{spec_id}'.")
        fm_status = str(frontmatter.get("status", "")).strip().lower()
        if fm_status not in _VALID_STAGE1_DELTA_STATUSES:
            raise RuntimeError(
                f"Stage 1 SpecDelta status '{fm_status}' must be one of {sorted(_VALID_STAGE1_DELTA_STATUSES)}."
            )
        direct_targets: list[str] = []
        for item in extract_delta_mutations(frontmatter):
            target = item.get("target")
            if not isinstance(target, str) or not target.strip():
                raise RuntimeError("SpecDelta mutation entry has missing or non-string 'target'.")
            cleaned_target = target.strip()
            if cleaned_target not in direct_targets:
                direct_targets.append(cleaned_target)

        lock_scopes_list = list(direct_targets)
        if self._index_service is not None:
            direct_set = set(direct_targets)
            seen_blast: set[str] = set()
            for target in direct_targets:
                try:
                    blast_payload = await self._index_service.aget_blast_radius(target, depth=1)
                except Exception as exc:
                    logging.getLogger(__name__).warning("Blast-radius lookup failed for '%s': %s", target, exc)
                    continue
                for dep_id in _extract_blast_radius_ids(blast_payload):
                    if dep_id not in direct_set and dep_id not in seen_blast:
                        seen_blast.add(dep_id)
                        lock_scopes_list.append(f"blast:{dep_id}")

        branch = f"factory/ticket-{ticket_id}"
        pr_ref = await self._broker.open_draft_pr(
            DraftSpecPRRequest(
                branch=branch,
                base_branch=self._base_ref.removeprefix("origin/"),
                title=f"[Spec] {spec_id}: {title}",
                body=f"Draft SpecDelta `{spec_id}` for ticket #{ticket_id} (repo_id={repo_id}).",
                commit_message=f"spec: propose {spec_id} for ticket #{ticket_id}",
                files=[delta_change],
                draft=True,
            )
        )
        if self._state_store is not None:
            await self._state_store.record_draft_pr(
                ticket_id,
                pr_number=pr_ref.number,
                branch_name=pr_ref.branch,
                draft_head_sha=pr_ref.head_sha,
                dlt_id=spec_id,
                approved_contract_hash=contract_hash,
                state="awaiting_spec_approval",
            )
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:planner",
                event_type="draft_spec_pr_opened",
                payload={
                    "spec_id": spec_id,
                    "pr_number": pr_ref.number,
                    "head_sha": pr_ref.head_sha,
                    "delta_path": delta_change.path,
                    "contract_hash": contract_hash,
                },
            )
        return DraftSpecPlan(
            pr_number=pr_ref.number,
            branch=pr_ref.branch,
            head_sha=pr_ref.head_sha,
            contract_hash=contract_hash,
            lock_scopes=tuple(lock_scopes_list),
            delta_path=delta_change.path,
        )

    async def build_and_verify(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        expected_contract_hash: str,
        provider: str,
        model: str,
        title: str = "",
        body: str = "",
        file_paths: Sequence[str] = (),
        delta_path: str = "",
    ) -> BuildVerifyOutcome:
        self._assert_repo_id(repo_id)

        async def _fail(error: str) -> BuildVerifyOutcome:
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "failed")
            return BuildVerifyOutcome(ok=False, error=error)

        has_spec = spec_id is not None
        has_pr = pr_number is not None
        has_hash = bool(expected_contract_hash.strip())
        if any((has_spec, has_pr, has_hash)) and not all((has_spec, has_pr, has_hash)):
            return await _fail(
                "Partial Planned/Direct arguments rejected: provide all of spec_id, pr_number, and expected_contract_hash, or none."
            )
        is_planned = all((has_spec, has_pr, has_hash))
        resolved_delta_path: str | None = None
        if is_planned and spec_id is not None:
            cleaned_delta_path = delta_path.strip()
            if cleaned_delta_path:
                if not _delta_path_matches_spec_id(cleaned_delta_path, spec_id):
                    return await _fail(f"Provided delta_path '{cleaned_delta_path}' does not match '{spec_id}'.")
                resolved_delta_path = cleaned_delta_path
            else:
                resolved_delta_path = f"eidos/deltas/{_normalize_spec_id(spec_id)}.md"

        approved_delta_md = ""
        # Planned mode: verify pinned Draft PR head commit before spending builder compute.
        if is_planned and resolved_delta_path is not None and pr_number is not None:
            pr_ref = PullRequestRef(
                forge=self._broker.forge,
                owner=self._repo_owner,
                repo=self._repo_name,
                number=pr_number,
                branch=branch,
                head_sha=base_head_sha,
                url=f"pr://{pr_number}",
                draft=True,
            )
            pre_check, approved_delta_md = await verify_and_fetch_pinned_spec_approval(
                self._broker,
                pr_ref=pr_ref,
                delta_path=resolved_delta_path,
                expected_contract_hash=expected_contract_hash,
                sections=self._hash_sections,
            )
            if not pre_check.approved:
                return await _fail(pre_check.reason)

        resolved_provider, api_key_env = self._resolve_provider(provider)
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "building")

        prompt_lines: list[str] = []
        if is_planned:
            prompt_lines.append(
                f"Implement approved SpecDelta {spec_id} ({resolved_delta_path}) for ticket #{ticket_id} (repo_id={repo_id})."
            )
        else:
            prompt_lines.append(f"Implement Direct Mode fix for ticket #{ticket_id} (repo_id={repo_id}).")
        if title.strip():
            prompt_lines.append(f"Title: {title.strip()}")
        if body.strip():
            prompt_lines.append(f"Details:\n{body.strip()[:_MAX_PROMPT_DELTA_CHARS]}")
        if file_paths:
            prompt_lines.append(f"Target files: {', '.join(file_paths)}")
        if approved_delta_md.strip():
            prompt_lines.append(f"Approved SpecDelta:\n{approved_delta_md[:_MAX_PROMPT_DELTA_CHARS]}")

        seeded_builder_repo: Path | None = None
        stage_repo = self._repo_path
        stage_base_ref = self._base_ref
        if is_planned and resolved_delta_path is not None and approved_delta_md and (self._repo_path / ".git").exists():
            try:
                seeded_builder_repo = await asyncio.to_thread(
                    _create_seeded_temp_repo,
                    self._repo_path,
                    self._base_ref,
                    seed_files=(FileChange(path=resolved_delta_path, content=approved_delta_md, action="create"),),
                    prefix="eidos-factory-builder-",
                )
                stage_repo = seeded_builder_repo
                stage_base_ref = "HEAD"
            except (RuntimeError, ValueError) as exc:
                return await _fail(f"Failed to seed Stage 2 workspace: {exc}")

        try:
            try:
                output = await self._sandbox_runner.run_stage(
                    role="builder",
                    prompt=self._compose_stage_prompt("builder", "\n\n".join(prompt_lines)),
                    repo_path=stage_repo,
                    base_ref=stage_base_ref,
                    provider=resolved_provider,
                    model=model,
                    api_key_env=api_key_env,
                    read_only=False,
                    timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
                    max_turns=self._config.x_eidos.runners.max_turns_per_stage,
                )
            except (RuntimeError, ValueError) as exc:
                return await _fail(f"Builder execution/extraction failed: {exc}")

            if self._state_store is not None:
                await self._state_store.record_worker_run(
                    ticket_id=ticket_id,
                    stage="build",
                    provider=resolved_provider,
                    model=model,
                    harness=self._config.worker_defaults.harness or "goose",
                    exit_code=output.exit_code,
                )
            if output.timed_out or output.exit_code != 0:
                return await _fail(f"Builder failed (exit={output.exit_code}).")
            if not output.patch_text.strip() and not output.file_changes:
                return await _fail("Builder produced empty patch and zero file changes.")

            try:
                _check_unique_file_changes(output.file_changes)
            except ValueError as exc:
                return await _fail(str(exc))

            violations = self._check_protected(output.patch_text, output.file_changes)
            symlink_paths = extract_patch_symlink_paths(output.patch_text)
            if violations or symlink_paths:
                all_bad = list(dict.fromkeys([*violations, *symlink_paths]))
                return await _fail(f"Protected path or symlink violations: {', '.join(all_bad)}")

            # Planned mode: reject duplicates/deletions and re-hash emitted SpecDelta.
            if is_planned and spec_id is not None:
                try:
                    emitted_delta = _extract_unique_delta_change(output.file_changes, spec_id)
                except ValueError as exc:
                    return await _fail(str(exc))
                if emitted_delta is not None:
                    if resolved_delta_path is not None and emitted_delta.path != resolved_delta_path:
                        return await _fail(
                            f"Emitted SpecDelta '{emitted_delta.path}' does not match '{resolved_delta_path}'."
                        )
                    try:
                        post_check = evaluate_spec_approval(
                            emitted_delta.content,
                            expected_contract_hash,
                            sections=self._hash_sections,
                        )
                    except SpecApprovalError as exc:
                        return await _fail(f"Invalid SpecDelta in builder output: {exc}")
                    if not post_check.approved:
                        return await _fail(post_check.reason)
                elif seeded_builder_repo is None:
                    return await _fail(f"Missing SpecDelta '{resolved_delta_path}' in builder output.")
                else:
                    touched_patch_paths = extract_patch_paths(output.patch_text)
                    if any(_delta_path_matches_spec_id(p, spec_id) for p in touched_patch_paths):
                        return await _fail(
                            f"Patch modified SpecDelta '{resolved_delta_path}' without emitting verifiable content."
                        )

            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "verifying")

            # Verify against an isolated patched clone when repo_path is a git repository.
            temp_clone: Path | None = None
            verify_root = stage_repo
            effective_changes = output.file_changes
            if (stage_repo / ".git").exists() and (output.patch_text.strip() or output.file_changes):
                try:
                    if output.patch_text.strip():
                        temp_clone = await asyncio.to_thread(
                            _apply_patch_to_temp_clone, stage_repo, stage_base_ref, output.patch_text
                        )
                    else:
                        temp_clone = await asyncio.to_thread(_clone_repo_at_ref, stage_repo, stage_base_ref)
                        await asyncio.to_thread(_write_file_changes_to_clone, temp_clone, output.file_changes)
                    verify_root = temp_clone
                    if not effective_changes:
                        effective_changes = await asyncio.to_thread(_extract_file_changes_from_clone, temp_clone)
                except (RuntimeError, ValueError) as exc:
                    if temp_clone is not None:
                        await asyncio.to_thread(shutil.rmtree, temp_clone.parent, True)
                    return await _fail(f"Failed to prepare verification workspace: {exc}")

            if not effective_changes:
                if temp_clone is not None:
                    await asyncio.to_thread(shutil.rmtree, temp_clone.parent, True)
                return await _fail("Builder produced zero file changes.")

            try:
                ok, detail = await asyncio.to_thread(
                    lambda: self._eidos_verifier.verify_workspace(
                        repo_path=verify_root,
                        base_ref=stage_base_ref,
                        delta_id=spec_id if is_planned else None,
                        uncommitted=temp_clone is not None,
                    )
                )
                if not ok:
                    return await _fail(detail)

                if self._holdout is not None:
                    holdout_cfg = self._holdout
                    holdout_res: HoldoutSuiteResult = await asyncio.to_thread(
                        lambda: run_holdout_suite(
                            holdout_cfg.command,
                            suite_dir=holdout_cfg.suite_dir,
                            workspace_dir=verify_root,
                            timeout_seconds=holdout_cfg.timeout_seconds,
                            docker_config=holdout_cfg.docker_config,
                            allow_unsafe_host_exec=holdout_cfg.allow_unsafe_host_exec,
                        )
                    )
                    if not holdout_res.passed:
                        return await _fail(f"Holdout verification failed: {holdout_res.summary}")
            finally:
                if temp_clone is not None:
                    await asyncio.to_thread(shutil.rmtree, temp_clone.parent, True)

            artifact_digest = compute_artifact_digest(
                patch_text=output.patch_text,
                file_changes=effective_changes,
                repo_id=repo_id,
                ticket_id=ticket_id,
                pr_number=pr_number,
                branch=branch,
                base_head_sha=base_head_sha,
                spec_id=spec_id,
                delta_path=resolved_delta_path,
                spec_verified=is_planned,
            )
            await self._artifact_store.asave(
                StagedPatchArtifact(
                    patch_sha256=artifact_digest,
                    patch_text=output.patch_text,
                    file_changes=effective_changes,
                    repo_id=repo_id,
                    ticket_id=ticket_id,
                    pr_number=pr_number,
                    branch=branch,
                    base_head_sha=base_head_sha,
                    spec_id=spec_id,
                    delta_path=resolved_delta_path,
                    spec_verified=is_planned,
                )
            )
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "reviewing")
                await self._state_store.append_audit_event(
                    ticket_id=ticket_id,
                    actor="worker:builder",
                    event_type="build_verified",
                    payload={"patch_sha256": artifact_digest, "file_count": len(effective_changes)},
                )
            return BuildVerifyOutcome(ok=True, patch_sha256=artifact_digest)
        finally:
            if seeded_builder_repo is not None:
                await asyncio.to_thread(shutil.rmtree, seeded_builder_repo.parent, True)

    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
        provider: str | None = None,
    ) -> ReviewOutcome:
        self._assert_repo_id(repo_id)
        artifact = await self._artifact_store.aload(patch_sha256)
        if (
            artifact.repo_id != repo_id
            or artifact.ticket_id != ticket_id
            or artifact.spec_id != spec_id
            or artifact.pr_number != pr_number
        ):
            raise RuntimeError("Staged patch artifact metadata does not match review target.")
        resolved_provider, api_key_env = self._provider_api_key_env(provider or self._reviewer_provider)
        model = self._resolve_reviewer_model()

        review_repo: Path | None = None
        stage_repo = self._repo_path
        stage_base_ref = self._base_ref
        if (self._repo_path / ".git").exists() and (artifact.file_changes or artifact.patch_text.strip()):
            seed_files: list[FileChange] = []
            if (
                artifact.spec_verified
                and artifact.delta_path
                and artifact.base_head_sha
                and _HEX_SHA_RE.fullmatch(artifact.base_head_sha.strip())
            ):
                delta_md = await self._broker.get_file_contents(artifact.base_head_sha.strip(), artifact.delta_path)
                seed_files.append(FileChange(path=artifact.delta_path, content=delta_md, action="create"))
            review_repo = await asyncio.to_thread(
                _create_seeded_temp_repo,
                self._repo_path,
                self._base_ref,
                seed_files=tuple(seed_files),
                apply_changes=artifact.file_changes,
                patch_text="" if artifact.file_changes else artifact.patch_text,
                prefix="eidos-factory-review-",
            )
            stage_repo = review_repo
            stage_base_ref = "HEAD"

        changed_paths = ", ".join(change.path for change in artifact.file_changes) or "(none)"
        diff_excerpt = artifact.patch_text.strip()[:_MAX_PROMPT_DIFF_CHARS]
        prompt = (
            f"Review patch {artifact.patch_sha256} for ticket #{ticket_id} "
            f"(repo_id={repo_id}, spec_id={spec_id}, pr={pr_number}).\n"
            f"Changed files: {changed_paths}\n"
            f"Patch summary:\n{diff_excerpt}\n"
            'Return strictly JSON: {"approved": bool, "reason": str}.'
        )
        try:
            output = await self._sandbox_runner.run_stage(
                role="reviewer",
                prompt=self._compose_stage_prompt("reviewer", prompt),
                repo_path=stage_repo,
                base_ref=stage_base_ref,
                provider=resolved_provider,
                model=model,
                api_key_env=api_key_env,
                read_only=True,
                timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
                max_turns=self._config.x_eidos.runners.max_turns_per_stage,
            )
        finally:
            if review_repo is not None:
                await asyncio.to_thread(shutil.rmtree, review_repo.parent, True)

        if self._state_store is not None:
            await self._state_store.record_worker_run(
                ticket_id=ticket_id,
                stage="review",
                provider=resolved_provider,
                model=model,
                harness=self._config.worker_defaults.harness or "goose",
                exit_code=output.exit_code,
                patch_sha256=artifact.patch_sha256,
            )
        if output.timed_out or output.exit_code != 0:
            if self._state_store is not None:
                await self._state_store.update_ticket_state(ticket_id, "failed")
            return ReviewOutcome(approved=False, reason=f"Reviewer failed (exit={output.exit_code}).")
        verdict = _parse_review_verdict(output.stdout)
        await self._artifact_store.asave_review(
            artifact.patch_sha256,
            repo_id=repo_id,
            ticket_id=ticket_id,
            spec_id=spec_id,
            pr_number=pr_number,
            approved=verdict.approved,
            reason=verdict.reason,
        )
        if self._state_store is not None:
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:reviewer",
                event_type="review_completed",
                payload={"patch_sha256": artifact.patch_sha256, "approved": verdict.approved, "reason": verdict.reason},
            )
            if not verdict.approved:
                await self._state_store.update_ticket_state(ticket_id, "failed")
        return verdict

    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
        title: str = "",
    ) -> PublishOutcome:
        self._assert_repo_id(repo_id)
        artifact = await self._artifact_store.aload(patch_sha256)
        if (
            artifact.repo_id != repo_id
            or artifact.ticket_id != ticket_id
            or artifact.pr_number != pr_number
            or artifact.branch != branch
            or artifact.base_head_sha != base_head_sha
        ):
            raise RuntimeError("Staged patch artifact does not match publish target metadata.")
        if not await self._artifact_store.aload_review(
            patch_sha256,
            repo_id=repo_id,
            ticket_id=ticket_id,
            spec_id=artifact.spec_id,
            pr_number=pr_number,
        ):
            raise RuntimeError("Refusing to publish patch without passing independent review verdict.")

        pr_title = title.strip() or f"feat: implement ticket #{ticket_id}"
        if pr_number is None:
            pr_ref = await self._broker.open_draft_pr(
                DraftSpecPRRequest(
                    branch=branch,
                    base_branch=self._base_ref.removeprefix("origin/"),
                    title=title.strip() or f"fix: ticket #{ticket_id}",
                    body=f"Direct Mode verified patch `{artifact.patch_sha256[:12]}` (repo_id={repo_id}).",
                    commit_message=f"feat: implement ticket #{ticket_id}",
                    files=list(artifact.file_changes),
                    draft=False,
                )
            )
            if self._state_store is not None:
                await self._state_store.record_draft_pr(
                    ticket_id,
                    pr_number=pr_ref.number,
                    branch_name=pr_ref.branch,
                    draft_head_sha=pr_ref.head_sha,
                    state="awaiting_merge",
                )
                await self._state_store.append_audit_event(
                    ticket_id=ticket_id,
                    actor="worker:publisher",
                    event_type="pr_published",
                    payload={"pr_number": pr_ref.number, "head_sha": pr_ref.head_sha, "mode": "direct"},
                )
            return PublishOutcome(pr_number=pr_ref.number, head_sha=pr_ref.head_sha)

        if not artifact.spec_verified:
            raise RuntimeError("Refusing to push to existing Draft PR without verified Option 1 SpecDelta hash.")

        pr_ref = PullRequestRef(
            forge=self._broker.forge,
            owner=self._repo_owner,
            repo=self._repo_name,
            number=pr_number,
            branch=branch,
            head_sha=base_head_sha,
            url=f"pr://{pr_number}",
            draft=True,
        )
        pushed = await self._broker.push_and_mark_ready(
            CodePushRequest(
                pr=pr_ref,
                expected_head_sha=base_head_sha,
                title=pr_title,
                commit_message=f"feat: implement ticket #{ticket_id} ({artifact.patch_sha256[:12]})",
                files=list(artifact.file_changes),
                mark_ready=True,
            )
        )
        if self._state_store is not None:
            await self._state_store.update_ticket_state(ticket_id, "awaiting_merge")
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:publisher",
                event_type="pr_published",
                payload={"pr_number": pushed.number, "head_sha": pushed.head_sha, "mode": "planned"},
            )
        return PublishOutcome(pr_number=pushed.number, head_sha=pushed.head_sha)

    async def publish_commit_statuses(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        head_sha: str,
        is_planned: bool,
    ) -> None:
        self._assert_repo_id(repo_id)
        if is_planned:
            await self._broker.set_commit_status(
                CommitStatusReport(
                    sha=head_sha,
                    context=self._status_context,
                    state="success",
                    description="Approved SpecDelta hash verified",
                )
            )
        await self._broker.set_commit_status(
            CommitStatusReport(
                sha=head_sha,
                context="eidos/review",
                state="success",
                description="Independent review passed",
            )
        )
        if self._state_store is not None:
            await self._state_store.append_audit_event(
                ticket_id=ticket_id,
                actor="worker:publisher",
                event_type="commit_statuses_published",
                payload={"pr_number": pr_number, "head_sha": head_sha, "is_planned": is_planned},
            )

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        self._assert_repo_id(repo_id)
        if not (self._repo_path / ".git").exists():
            return await asyncio.to_thread(
                lambda: self._eidos_verifier.archive_deltas(repo_path=self._repo_path, keep_recent=keep_recent)
            )
        clone_dir = await asyncio.to_thread(
            _clone_repo_at_ref, self._repo_path, self._base_ref, prefix="eidos-factory-archive-"
        )
        try:
            archive_res = await asyncio.to_thread(
                lambda: self._eidos_verifier.archive_deltas(repo_path=clone_dir, keep_recent=keep_recent)
            )
            if archive_res.archived_count == 0:
                return archive_res
            changes = await asyncio.to_thread(_extract_file_changes_from_clone, clone_dir)
            if not changes:
                return archive_res
            branch = f"factory/archive-deltas-{uuid.uuid4().hex[:8]}"
            pr_ref = await self._broker.open_draft_pr(
                DraftSpecPRRequest(
                    branch=branch,
                    base_branch=self._base_ref.removeprefix("origin/"),
                    title=f"chore(eidos): archive {archive_res.archived_count} terminal SpecDeltas",
                    body=(
                        f"Automated `eidos delta archive --keep-recent {keep_recent}` maintenance for `{repo_slug}` "
                        f"({archive_res.archived_count} deltas archived)."
                    ),
                    commit_message=f"chore(eidos): archive {archive_res.archived_count} terminal SpecDeltas",
                    files=list(changes),
                    draft=False,
                )
            )
            return DeltaArchiveResult(archived_count=archive_res.archived_count, pr_number=pr_ref.number)
        finally:
            await asyncio.to_thread(shutil.rmtree, clone_dir.parent, True)
