"""Concrete zero-LLM-SDK StageExecutor with SHA-pinned spec re-hashing and full-payload artifact integrity."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import orjson

from eidos_factory.adapters.base import AdapterRequest, HarnessAdapter
from eidos_factory.adapters.goose import GooseAdapter
from eidos_factory.config.schema import FactoryConfig
from eidos_factory.forge_broker.base import (
    CodePushRequest,
    CommitStatusReport,
    DraftSpecPRRequest,
    FileChange,
    ForgeBroker,
    PullRequestRef,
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
_OPENAI_O_SERIES_RE = re.compile(r"\Ao[1-9](?:[-_.]|\Z)")
_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")


def _minimal_env() -> dict[str, str]:
    """Strip ambient forge tokens, database DSNs, and model API keys from verifier subprocesses."""
    return {key: os.environ[key] for key in _ALLOWLISTED_ENV_KEYS if key in os.environ}


def _extract_assistant_text_from_goose(parsed: object) -> str | None:
    """Extract final assistant text from a Goose CLI JSON envelope if present."""
    if not isinstance(parsed, dict):
        return None
    for key in ("result", "output", "response"):
        if isinstance(parsed.get(key), str):
            return parsed[key]
    messages = parsed.get("messages")
    if isinstance(messages, list):
        for msg in reversed(messages):
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            content = msg.get("content")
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
    return None


def _parse_review_verdict(stdout: str) -> ReviewOutcome:
    """Parse strict JSON review verdict (bare or wrapped in Goose CLI JSON), failing closed."""
    text = stdout.strip()
    if not text:
        return ReviewOutcome(approved=False, reason="Reviewer produced empty output.")
    try:
        parsed = orjson.loads(text)
    except orjson.JSONDecodeError:
        return ReviewOutcome(approved=False, reason="Reviewer output was not valid JSON.")
    if isinstance(parsed, dict) and isinstance(parsed.get("approved"), bool):
        reason = parsed.get("reason", "")
        return ReviewOutcome(approved=parsed["approved"], reason=str(reason)[:300] if reason is not None else "")
    nested_text = _extract_assistant_text_from_goose(parsed)
    if nested_text is not None:
        try:
            nested = orjson.loads(nested_text.strip())
        except orjson.JSONDecodeError:
            return ReviewOutcome(approved=False, reason="Reviewer assistant message was not valid JSON.")
        if isinstance(nested, dict) and isinstance(nested.get("approved"), bool):
            reason = nested.get("reason", "")
            return ReviewOutcome(approved=nested["approved"], reason=str(reason)[:300] if reason is not None else "")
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


def _apply_patch_to_temp_clone(repo_path: Path, base_ref: str, patch_text: str) -> Path:
    """Clone repo_path at base_ref into an isolated temp directory and apply patch_text cleanly."""
    if not _SAFE_REF_RE.fullmatch(base_ref) or ".." in base_ref:
        raise ValueError(f"Unsafe base_ref: '{base_ref}'.")
    temp_dir = Path(tempfile.mkdtemp(prefix="eidos-factory-verify-"))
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
        if patch_text.strip():
            symlinks = extract_patch_symlink_paths(patch_text)
            if symlinks:
                raise ValueError(f"Patch contains forbidden symlink entries: {', '.join(symlinks)}")
            patch_file = temp_dir / "patch.diff"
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
        return clone_dir
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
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
        if self._runner is None and self._docker_config.artifact_dir is not None:
            run_dir = self._docker_config.artifact_dir / uuid.uuid4().hex
            cfg = self._docker_config.model_copy(update={"base_ref": base_ref, "artifact_dir": run_dir})
            active_runner = LocalDockerRunner(self._adapter, config=cfg)
        else:
            cfg = self._docker_config.model_copy(update={"base_ref": base_ref})
            active_runner = self._runner or LocalDockerRunner(self._adapter, config=cfg)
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


class CliEidosVerifier:
    """Runs deterministic eidos validate/delta/drift/archive commands with shell=False and stripped env."""

    def __init__(self, *, eidos_binary: str = "eidos", timeout_seconds: int = 120) -> None:
        if not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool) or timeout_seconds < 1:
            raise ValueError("timeout_seconds must be a positive integer.")
        self._eidos_binary = eidos_binary
        self._timeout_seconds = timeout_seconds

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
        drift_args = (
            ["drift", "--uncommitted", "--strict", "--json"]
            if uncommitted
            else ["drift", "--base", base_ref, "--strict", "--json"]
        )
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


class PatchArtifactStore:
    """Write-once filesystem artifact store with canonical full-payload SHA-256 integrity."""

    def __init__(self, root_dir: str | Path) -> None:
        self._root = Path(root_dir).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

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
        self._atomic_write_json(
            target,
            {
                "patch_sha256": actual,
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
            },
        )
        return actual

    def load(self, patch_sha256: str) -> StagedPatchArtifact:
        target = self._artifact_path(patch_sha256)
        if target.is_symlink() or not target.is_file():
            raise FileNotFoundError(f"Verified patch artifact not found for digest '{patch_sha256}'.")
        data = orjson.loads(target.read_bytes())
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
    pinned_sha = pr_ref.head_sha.strip()
    if not _HEX_SHA_RE.fullmatch(pinned_sha):
        return SpecApprovalCheckResult(
            approved=False,
            expected_hash=expected_contract_hash.strip().lower(),
            actual_hash=None,
            reason="Draft PR head_sha must be a pinned full commit SHA (40 or 64 hex chars).",
        )
    delta_md = await broker.get_file_contents(pinned_sha, delta_path)
    return evaluate_spec_approval(delta_md, expected_contract_hash, sections=sections)


@dataclass(frozen=True, slots=True)
class HoldoutConfig:
    """Optional external holdout suite executed in an isolated container outside the builder sandbox."""

    command: tuple[str, ...]
    suite_dir: Path
    timeout_seconds: int = 300
    docker_config: DockerHoldoutConfig | None = None
    allow_unsafe_host_exec: bool = False


class FactoryStageExecutor:
    """Concrete StageExecutor coordinating sandboxes, Gatekeeper checks, holdout tests, and ForgeBroker.

    Note: In Direct Mode (pr_number is None), publish_and_mark_ready opens a Draft PR awaiting
    human merge approval (matching mergePolicy.mode='human'). Split commit-status publishing into
    a dedicated activity before enabling wave_auto retries at scale.
    """

    def __init__(
        self,
        *,
        config: FactoryConfig,
        repo_path: str | Path,
        broker: ForgeBroker,
        sandbox_runner: SandboxRunnerProtocol,
        artifact_store: PatchArtifactStore,
        eidos_verifier: EidosVerifierProtocol | None = None,
        holdout: HoldoutConfig | None = None,
        reviewer_provider: str | None = None,
        reviewer_model: str | None = None,
    ) -> None:
        self._config = config
        self._repo_path = Path(repo_path)
        self._broker = broker
        self._sandbox_runner = sandbox_runner
        self._artifact_store = artifact_store
        self._eidos_verifier = eidos_verifier or CliEidosVerifier()
        self._holdout = holdout
        if reviewer_provider is not None and reviewer_provider not in config.x_eidos.providers:
            raise ValueError(f"Configured reviewer_provider '{reviewer_provider}' is not in x-eidos.providers.")
        self._reviewer_provider = reviewer_provider
        self._reviewer_model = reviewer_model
        self._repo_owner = config.repositories[0].owner
        self._repo_name = config.repositories[0].name
        self._hash_sections = tuple(config.x_eidos.spec_approval.hash_sections)
        self._protected_paths = tuple(config.x_eidos.protected_paths)
        self._status_context = config.x_eidos.spec_approval.status_context
        self._base_ref = config.x_eidos.base_ref

    def _provider_api_key_env(self, provider: str | None = None) -> tuple[str, str]:
        providers = self._config.x_eidos.providers
        if provider is not None:
            if provider not in providers:
                raise ValueError(f"Provider '{provider}' is not configured under x-eidos.providers.")
            return provider, providers[provider].api_key_env
        if providers:
            first_name = sorted(providers)[0]
            return first_name, providers[first_name].api_key_env
        raise ValueError("No model provider configured under x-eidos.providers.")

    def _resolve_provider_for_model(self, model: str) -> tuple[str, str]:
        providers = self._config.x_eidos.providers
        lower = model.strip().lower()
        target_family: str | None = None
        if lower.startswith("claude"):
            target_family = "anthropic"
        elif lower.startswith("gpt") or _OPENAI_O_SERIES_RE.match(lower):
            target_family = "openai"
        elif lower.startswith("gemini"):
            target_family = "google"
        if target_family is not None:
            if target_family in providers:
                return target_family, providers[target_family].api_key_env
            for name, pcfg in sorted(providers.items()):
                if target_family in name.lower():
                    return name, pcfg.api_key_env
            raise ValueError(f"No configured provider matches model family '{target_family}' for '{model}'.")
        raise ValueError(f"Cannot infer provider family for model '{model}'.")

    def _check_protected(self, patch_text: str, changes: Sequence[FileChange]) -> list[str]:
        paths = list(extract_patch_paths(patch_text))
        for change in changes:
            if change.path not in paths:
                paths.append(change.path)
        return find_protected_path_violations(paths, self._protected_paths)

    async def run_exploration_spike(self, repo_id: int, ticket_id: int, spec_id: str, model: str) -> None:
        provider, api_key_env = self._resolve_provider_for_model(model)
        output = await self._sandbox_runner.run_stage(
            role="researcher",
            prompt=f"Run isolated exploration spike {spec_id} for ticket {ticket_id} (repo_id={repo_id}).",
            repo_path=self._repo_path,
            base_ref=self._base_ref,
            provider=provider,
            model=model,
            api_key_env=api_key_env,
            read_only=False,
            timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
            max_turns=self._config.x_eidos.runners.max_turns_per_stage,
        )
        if output.timed_out or output.exit_code != 0:
            raise RuntimeError(f"Exploration spike {spec_id} failed (exit={output.exit_code}).")

    async def open_draft_spec_pr(
        self, repo_id: int, ticket_id: int, spec_id: str, title: str, model: str
    ) -> DraftSpecPlan:
        provider, api_key_env = self._resolve_provider_for_model(model)
        output = await self._sandbox_runner.run_stage(
            role="planner",
            prompt=f"Create Draft SpecDelta {spec_id} (status: in_review) for ticket {ticket_id}: {title}",
            repo_path=self._repo_path,
            base_ref=self._base_ref,
            provider=provider,
            model=model,
            api_key_env=api_key_env,
            read_only=False,
            timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
            max_turns=self._config.x_eidos.runners.max_turns_per_stage,
        )
        if output.timed_out or output.exit_code != 0:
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
        lock_scopes_list: list[str] = []
        for item in extract_delta_mutations(frontmatter):
            target = item.get("target")
            if not isinstance(target, str) or not target.strip():
                raise RuntimeError("SpecDelta mutation entry has missing or non-string 'target'.")
            lock_scopes_list.append(target.strip())
        branch = f"factory/ticket-{ticket_id}"
        pr_ref = await self._broker.open_draft_pr(
            DraftSpecPRRequest(
                branch=branch,
                base_branch=self._base_ref.removeprefix("origin/"),
                title=f"[Spec] {spec_id}: {title}",
                body=f"Draft SpecDelta `{spec_id}` for ticket #{ticket_id} (repo_id={repo_id}).",
                commit_message=f"spec: propose {spec_id} for ticket #{ticket_id}",
                files=[delta_change],
            )
        )
        self._artifact_store.save_draft_delta_path(repo_id, ticket_id, spec_id, delta_change.path)
        return DraftSpecPlan(
            pr_number=pr_ref.number,
            branch=pr_ref.branch,
            head_sha=pr_ref.head_sha,
            contract_hash=contract_hash,
            lock_scopes=tuple(lock_scopes_list),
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
        model: str,
    ) -> BuildVerifyOutcome:
        has_spec = spec_id is not None
        has_pr = pr_number is not None
        has_hash = bool(expected_contract_hash.strip())
        if any((has_spec, has_pr, has_hash)) and not all((has_spec, has_pr, has_hash)):
            return BuildVerifyOutcome(
                ok=False,
                error="Partial Planned/Direct arguments rejected: provide all of spec_id, pr_number, and expected_contract_hash, or none.",
            )
        is_planned = all((has_spec, has_pr, has_hash))
        delta_path: str | None = None
        if is_planned and spec_id is not None:
            saved_path = self._artifact_store.load_draft_delta_path(repo_id, ticket_id, spec_id)
            delta_path = saved_path or f"eidos/deltas/{_normalize_spec_id(spec_id)}.md"

        # Planned mode: verify pinned Draft PR head commit before spending builder compute.
        if is_planned and delta_path is not None and pr_number is not None:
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
            pre_check = await verify_pinned_spec_approval(
                self._broker,
                pr_ref=pr_ref,
                delta_path=delta_path,
                expected_contract_hash=expected_contract_hash,
                sections=self._hash_sections,
            )
            if not pre_check.approved:
                return BuildVerifyOutcome(ok=False, error=pre_check.reason)

        provider, api_key_env = self._resolve_provider_for_model(model)
        prompt = (
            f"Implement approved SpecDelta {spec_id} for ticket {ticket_id} (repo_id={repo_id})."
            if is_planned
            else f"Implement Direct Mode fix for ticket {ticket_id} (repo_id={repo_id})."
        )
        output = await self._sandbox_runner.run_stage(
            role="builder",
            prompt=prompt,
            repo_path=self._repo_path,
            base_ref=self._base_ref,
            provider=provider,
            model=model,
            api_key_env=api_key_env,
            read_only=False,
            timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
            max_turns=self._config.x_eidos.runners.max_turns_per_stage,
        )
        if output.timed_out or output.exit_code != 0:
            return BuildVerifyOutcome(ok=False, error=f"Builder failed (exit={output.exit_code}).")

        try:
            _check_unique_file_changes(output.file_changes)
        except ValueError as exc:
            return BuildVerifyOutcome(ok=False, error=str(exc))

        violations = self._check_protected(output.patch_text, output.file_changes)
        symlink_paths = extract_patch_symlink_paths(output.patch_text)
        if violations or symlink_paths:
            all_bad = list(dict.fromkeys([*violations, *symlink_paths]))
            return BuildVerifyOutcome(ok=False, error=f"Protected path or symlink violations: {', '.join(all_bad)}")

        # Planned mode: reject duplicates/deletions and re-hash emitted SpecDelta.
        if is_planned and spec_id is not None:
            try:
                emitted_delta = _extract_unique_delta_change(output.file_changes, spec_id)
            except ValueError as exc:
                return BuildVerifyOutcome(ok=False, error=str(exc))
            if emitted_delta is None or (delta_path is not None and emitted_delta.path != delta_path):
                return BuildVerifyOutcome(ok=False, error=f"Missing SpecDelta '{delta_path}' in builder output.")
            try:
                post_check = evaluate_spec_approval(
                    emitted_delta.content,
                    expected_contract_hash,
                    sections=self._hash_sections,
                )
            except SpecApprovalError as exc:
                return BuildVerifyOutcome(ok=False, error=f"Invalid SpecDelta in builder output: {exc}")
            if not post_check.approved:
                return BuildVerifyOutcome(ok=False, error=post_check.reason)

        # Verify against an isolated patched clone when repo_path is a git repository.
        temp_clone: Path | None = None
        verify_root = self._repo_path
        if (self._repo_path / ".git").exists() and output.patch_text.strip():
            try:
                temp_clone = await asyncio.to_thread(
                    _apply_patch_to_temp_clone, self._repo_path, self._base_ref, output.patch_text
                )
                verify_root = temp_clone
            except (RuntimeError, ValueError) as exc:
                return BuildVerifyOutcome(ok=False, error=f"Failed to prepare verification workspace: {exc}")

        try:
            ok, detail = await asyncio.to_thread(
                lambda: self._eidos_verifier.verify_workspace(
                    repo_path=verify_root,
                    base_ref=self._base_ref,
                    delta_id=spec_id if is_planned else None,
                    uncommitted=temp_clone is not None,
                )
            )
            if not ok:
                return BuildVerifyOutcome(ok=False, error=detail)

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
                    return BuildVerifyOutcome(ok=False, error=f"Holdout verification failed: {holdout_res.summary}")
        finally:
            if temp_clone is not None:
                shutil.rmtree(temp_clone.parent, ignore_errors=True)

        artifact_digest = compute_artifact_digest(
            patch_text=output.patch_text,
            file_changes=output.file_changes,
            repo_id=repo_id,
            ticket_id=ticket_id,
            pr_number=pr_number,
            branch=branch,
            base_head_sha=base_head_sha,
            spec_id=spec_id,
            delta_path=delta_path,
            spec_verified=is_planned,
        )
        self._artifact_store.save(
            StagedPatchArtifact(
                patch_sha256=artifact_digest,
                patch_text=output.patch_text,
                file_changes=output.file_changes,
                repo_id=repo_id,
                ticket_id=ticket_id,
                pr_number=pr_number,
                branch=branch,
                base_head_sha=base_head_sha,
                spec_id=spec_id,
                delta_path=delta_path,
                spec_verified=is_planned,
            )
        )
        return BuildVerifyOutcome(ok=True, patch_sha256=artifact_digest)

    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
    ) -> ReviewOutcome:
        artifact = self._artifact_store.load(patch_sha256)
        if (
            artifact.repo_id != repo_id
            or artifact.ticket_id != ticket_id
            or artifact.spec_id != spec_id
            or artifact.pr_number != pr_number
        ):
            raise RuntimeError("Staged patch artifact metadata does not match review target.")
        provider, api_key_env = self._provider_api_key_env(self._reviewer_provider)
        model = self._reviewer_model or self._config.worker_defaults.model or "default"
        output = await self._sandbox_runner.run_stage(
            role="reviewer",
            prompt=(
                f"Review patch {artifact.patch_sha256} for ticket {ticket_id} "
                f"(repo_id={repo_id}, spec_id={spec_id}, pr={pr_number}). "
                'Return strictly JSON: {"approved": bool, "reason": str}.'
            ),
            repo_path=self._repo_path,
            base_ref=self._base_ref,
            provider=provider,
            model=model,
            api_key_env=api_key_env,
            read_only=True,
            timeout_seconds=self._config.x_eidos.runners.default_timeout_seconds,
            max_turns=self._config.x_eidos.runners.max_turns_per_stage,
        )
        if output.timed_out or output.exit_code != 0:
            return ReviewOutcome(approved=False, reason=f"Reviewer failed (exit={output.exit_code}).")
        verdict = _parse_review_verdict(output.stdout)
        self._artifact_store.save_review(
            artifact.patch_sha256,
            repo_id=repo_id,
            ticket_id=ticket_id,
            spec_id=spec_id,
            pr_number=pr_number,
            approved=verdict.approved,
            reason=verdict.reason,
        )
        return verdict

    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
    ) -> PublishOutcome:
        artifact = self._artifact_store.load(patch_sha256)
        if (
            artifact.repo_id != repo_id
            or artifact.ticket_id != ticket_id
            or artifact.pr_number != pr_number
            or artifact.branch != branch
            or artifact.base_head_sha != base_head_sha
        ):
            raise RuntimeError("Staged patch artifact does not match publish target metadata.")
        if not self._artifact_store.load_review(
            patch_sha256,
            repo_id=repo_id,
            ticket_id=ticket_id,
            spec_id=artifact.spec_id,
            pr_number=pr_number,
        ):
            raise RuntimeError("Refusing to publish patch without passing independent review verdict.")
        if pr_number is None:
            pr_ref = await self._broker.open_draft_pr(
                DraftSpecPRRequest(
                    branch=branch,
                    base_branch=self._base_ref.removeprefix("origin/"),
                    title=f"fix: ticket #{ticket_id}",
                    body=f"Direct Mode verified patch `{artifact.patch_sha256[:12]}` (repo_id={repo_id}).",
                    commit_message=f"feat: implement ticket #{ticket_id}",
                    files=list(artifact.file_changes),
                )
            )
            await self._broker.set_commit_status(
                CommitStatusReport(
                    sha=pr_ref.head_sha,
                    context="eidos/review",
                    state="success",
                    description="Independent review passed",
                )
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
                title=f"feat: implement ticket #{ticket_id}",
                commit_message=f"feat: implement ticket #{ticket_id} ({artifact.patch_sha256[:12]})",
                files=list(artifact.file_changes),
                mark_ready=True,
            )
        )
        await self._broker.set_commit_status(
            CommitStatusReport(
                sha=pushed.head_sha,
                context=self._status_context,
                state="success",
                description="Approved SpecDelta hash verified",
            )
        )
        await self._broker.set_commit_status(
            CommitStatusReport(
                sha=pushed.head_sha,
                context="eidos/review",
                state="success",
                description="Independent review passed",
            )
        )
        return PublishOutcome(pr_number=pushed.number, head_sha=pushed.head_sha)

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        _ = (repo_id, repo_slug)
        return await asyncio.to_thread(
            lambda: self._eidos_verifier.archive_deltas(repo_path=self._repo_path, keep_recent=keep_recent)
        )
