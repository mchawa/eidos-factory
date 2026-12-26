"""Read-only Eidos context and blast-radius index service backed by CLI --json."""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import orjson

from factory_core.contracts.index import BlastConfidence, ContextTier, IndexServiceError

if TYPE_CHECKING:
    from index_service.services.snapshots import IndexSnapshotBuilder

_MAX_CONTEXT_FILES = 200
_VALID_TIERS: frozenset[str] = frozenset({"anchor", "guardrails", "deep"})
_VALID_CONFIDENCE: frozenset[str] = frozenset({"observed", "derived", "inferred"})
_FORBIDDEN_CSV_CHARS = (",", "{", "}", "*", "?", "[", "]", "\x00", "\n", "\r")
_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")


def _minimal_index_env() -> dict[str, str]:
    """Strip FACTORY_API_TOKEN, INDEX_READ_TOKEN, forge secrets, and DB DSNs from eidos CLI subprocesses."""
    return {key: os.environ[key] for key in _ALLOWLISTED_ENV_KEYS if key in os.environ}


def _validate_token_safe(value: str, *, label: str) -> str:
    if any(ch in value for ch in _FORBIDDEN_CSV_CHARS):
        raise IndexServiceError(f"Unsafe or empty {label}: '{value}'")
    cleaned = value.strip()
    if not cleaned or cleaned.startswith("-"):
        raise IndexServiceError(f"Unsafe or empty {label}: '{value}'")
    return cleaned


def _validate_repo_relative_path(raw_path: str, *, repo_root: Path | None = None) -> str:
    cleaned = _validate_token_safe(raw_path.replace("\\", "/"), label="file path")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if (
        not cleaned
        or cleaned[0].isspace()
        or cleaned.startswith("-")
        or cleaned.startswith("/")
        or ".." in cleaned.split("/")
    ):
        raise IndexServiceError(f"Unsafe repository-relative file path: '{raw_path}'")
    if repo_root is not None:
        root_resolved = repo_root.resolve()
        candidate = (root_resolved / cleaned).resolve()
        if not candidate.is_relative_to(root_resolved):
            raise IndexServiceError(f"Path escapes repository root: '{raw_path}'")
    return cleaned


class ReadOnlyIndexService:
    """Executes read-only eidos context and blast-radius queries against single or multi-repo worktrees."""

    def __init__(
        self,
        repo_path: str | Path | None = None,
        *,
        snapshot_builder: IndexSnapshotBuilder | None = None,
        eidos_binary: str = "eidos",
        timeout_seconds: int = 30,
        max_concurrent_queries: int = 8,
    ) -> None:
        if timeout_seconds < 1:
            raise ValueError("timeout_seconds must be >= 1.")
        if max_concurrent_queries < 1:
            raise ValueError("max_concurrent_queries must be >= 1.")
        self.repo_path: Path | None = Path(repo_path) if repo_path is not None else None
        self.snapshot_builder = snapshot_builder
        self.eidos_binary = eidos_binary
        self.timeout_seconds = timeout_seconds
        self.max_concurrent_queries = max_concurrent_queries
        self._semaphore: asyncio.Semaphore | None = None
        self._semaphore_loop: asyncio.AbstractEventLoop | None = None

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not loop:
            self._semaphore = asyncio.Semaphore(self.max_concurrent_queries)
            self._semaphore_loop = loop
        return self._semaphore

    def _resolve_repo_root(self, *, repo_id: int | None = None, sha: str | None = None) -> Path:
        if repo_id is not None:
            if self.snapshot_builder is None:
                raise IndexServiceError(
                    "Multi-repo worktree routing is not enabled.",
                    status_code=404,
                    public_message="Repository not found.",
                )
            resolved = self.snapshot_builder.resolve_worktree_path(repo_id, sha=sha)
            if resolved is None:
                raise IndexServiceError(
                    f"No checked-out worktree available for repo_id={repo_id}, sha={sha!r}.",
                    status_code=404,
                    public_message="Requested repository or commit checkout not found.",
                )
            return resolved

        if sha is not None:
            if self.snapshot_builder is not None:
                repos = self.snapshot_builder.list_repos()
                if len(repos) == 1:
                    resolved = self.snapshot_builder.resolve_worktree_path(repos[0].repo_id, sha=sha)
                    if resolved is not None:
                        return resolved
            raise IndexServiceError(
                f"Requested commit checkout '{sha}' not found.",
                status_code=404,
                public_message="Requested commit checkout not found.",
            )

        if self.repo_path is not None:
            return self.repo_path

        if self.snapshot_builder is not None:
            repos = self.snapshot_builder.list_repos()
            if len(repos) == 1:
                resolved = self.snapshot_builder.resolve_worktree_path(repos[0].repo_id)
                if resolved is not None:
                    return resolved
            if len(repos) > 1:
                raise IndexServiceError(
                    "Multiple repositories are configured; specify 'repo_id'.",
                    status_code=400,
                    public_message="Specify 'repo_id' when querying a multi-repository index service.",
                )

        raise IndexServiceError(
            "No repository checkout configured.",
            status_code=404,
            public_message="No repository checkout is currently available.",
        )

    @staticmethod
    def _parse_cli_output(returncode: int, stdout: str, stderr: str) -> dict[str, Any]:
        if returncode != 0:
            detail = (stderr or stdout).strip()[:300]
            raise IndexServiceError(
                f"Eidos CLI exited {returncode}: {detail}",
                status_code=502,
                public_message="Index query failed.",
            )
        try:
            data = orjson.loads(stdout)
        except orjson.JSONDecodeError as exc:
            raise IndexServiceError(
                "Eidos CLI returned invalid JSON.",
                status_code=502,
                public_message="Index backend returned invalid JSON.",
            ) from exc
        if not isinstance(data, dict):
            raise IndexServiceError(
                "Eidos CLI JSON response must be an object.",
                status_code=502,
                public_message="Index backend returned unexpected JSON.",
            )
        return data

    def _run_eidos_json(self, args: Sequence[str], *, cwd: Path) -> dict[str, Any]:
        argv = [self.eidos_binary, *args]
        try:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=_minimal_index_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise IndexServiceError(
                f"Eidos CLI timed out after {self.timeout_seconds}s.",
                status_code=504,
                public_message="Index query timed out.",
            ) from exc
        except OSError as exc:
            raise IndexServiceError(
                f"Failed to run Eidos CLI query: {exc}",
                status_code=502,
                public_message="Index backend unavailable.",
            ) from exc
        return self._parse_cli_output(proc.returncode, proc.stdout, proc.stderr)

    async def _arun_eidos_json(self, args: Sequence[str], *, cwd: Path) -> dict[str, Any]:
        sem = self._get_semaphore()
        async with sem:
            try:
                proc = await asyncio.create_subprocess_exec(
                    self.eidos_binary,
                    *args,
                    cwd=cwd,
                    env=_minimal_index_env(),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as exc:
                raise IndexServiceError(
                    f"Failed to run Eidos CLI query: {exc}",
                    status_code=502,
                    public_message="Index backend unavailable.",
                ) from exc

            try:
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_seconds)
            except TimeoutError as exc:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
                raise IndexServiceError(
                    f"Eidos CLI timed out after {self.timeout_seconds}s.",
                    status_code=504,
                    public_message="Index query timed out.",
                ) from exc
            except asyncio.CancelledError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
                raise

            rc = proc.returncode if proc.returncode is not None else 1
            return self._parse_cli_output(
                rc,
                stdout_b.decode("utf-8", errors="replace"),
                stderr_b.decode("utf-8", errors="replace"),
            )

    def _build_context_args(
        self,
        *,
        files: Sequence[str],
        component: str | None,
        components: Sequence[str],
        tier: ContextTier,
        repo_root: Path,
    ) -> list[str]:
        if tier not in _VALID_TIERS:
            raise IndexServiceError(f"Invalid context tier: '{tier}'")
        if len(files) > _MAX_CONTEXT_FILES:
            raise IndexServiceError(f"At most {_MAX_CONTEXT_FILES} files may be requested per query.")
        if component is not None and components:
            raise IndexServiceError("Specify either 'component' or 'components', not both.")
        if len(components) > 1:
            raise IndexServiceError("eidos context -c accepts only a single component ID per query.")
        target_component = component if component is not None else (components[0] if components else None)
        if not files and not target_component:
            raise IndexServiceError("Provide at least one file path or a component ID.")
        args = ["context", "--tier", tier, "--json"]
        if files:
            safe_files = [_validate_repo_relative_path(f, repo_root=repo_root) for f in files]
            args.extend(["-f", ",".join(safe_files)])
        if target_component is not None:
            safe_component = _validate_token_safe(target_component, label="component ID")
            args.extend(["-c", safe_component])
        return args

    def _build_blast_radius_args(
        self,
        target: str,
        *,
        depth: int,
        min_confidence: BlastConfidence,
        repo_root: Path,
    ) -> list[str]:
        if isinstance(depth, bool) or depth < 1 or depth > 3:
            raise IndexServiceError("depth must be between 1 and 3.")
        if min_confidence not in _VALID_CONFIDENCE:
            raise IndexServiceError(f"Invalid min_confidence: '{min_confidence}'")
        safe_target = _validate_token_safe(target, label="blast-radius target")
        if "/" in safe_target or "\\" in safe_target or ".." in safe_target:
            safe_target = _validate_repo_relative_path(safe_target, repo_root=repo_root)
        else:
            root_resolved = repo_root.resolve()
            if not (root_resolved / safe_target).resolve().is_relative_to(root_resolved):
                raise IndexServiceError(f"Path escapes repository root: '{target}'")
        return [
            "index",
            "blast-radius",
            "--depth",
            str(depth),
            "--min-confidence",
            min_confidence,
            "--json",
            "--",
            safe_target,
        ]

    def get_context(
        self,
        *,
        files: Sequence[str] = (),
        component: str | None = None,
        components: Sequence[str] = (),
        tier: ContextTier = "guardrails",
        repo_id: int | None = None,
        sha: str | None = None,
    ) -> dict[str, Any]:
        """Return a read-only Eidos governance context slice for files or a single entity ID."""
        repo_root = self._resolve_repo_root(repo_id=repo_id, sha=sha)
        args = self._build_context_args(
            files=files,
            component=component,
            components=components,
            tier=tier,
            repo_root=repo_root,
        )
        return self._run_eidos_json(args, cwd=repo_root)

    async def aget_context(
        self,
        *,
        files: Sequence[str] = (),
        component: str | None = None,
        components: Sequence[str] = (),
        tier: ContextTier = "guardrails",
        repo_id: int | None = None,
        sha: str | None = None,
    ) -> dict[str, Any]:
        """Async concurrency-bounded read-only Eidos governance context query."""
        repo_root = self._resolve_repo_root(repo_id=repo_id, sha=sha)
        args = self._build_context_args(
            files=files,
            component=component,
            components=components,
            tier=tier,
            repo_root=repo_root,
        )
        return await self._arun_eidos_json(args, cwd=repo_root)

    def get_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: BlastConfidence = "derived",
        repo_id: int | None = None,
        sha: str | None = None,
    ) -> dict[str, Any]:
        """Return k-hop AST/spec dependents for an entity ID or repo-relative path."""
        repo_root = self._resolve_repo_root(repo_id=repo_id, sha=sha)
        args = self._build_blast_radius_args(
            target,
            depth=depth,
            min_confidence=min_confidence,
            repo_root=repo_root,
        )
        return self._run_eidos_json(args, cwd=repo_root)

    async def aget_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: BlastConfidence = "derived",
        repo_id: int | None = None,
        sha: str | None = None,
    ) -> dict[str, Any]:
        """Async concurrency-bounded k-hop AST/spec blast-radius query."""
        repo_root = self._resolve_repo_root(repo_id=repo_id, sha=sha)
        args = self._build_blast_radius_args(
            target,
            depth=depth,
            min_confidence=min_confidence,
            repo_root=repo_root,
        )
        return await self._arun_eidos_json(args, cwd=repo_root)


__all__ = ["ReadOnlyIndexService"]
