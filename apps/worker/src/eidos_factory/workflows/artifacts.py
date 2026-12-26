"""Digest-keyed staged patch artifact stores (filesystem and PostgreSQL) for worker activities."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import orjson

from eidos_factory.db.repository import FactoryStateStore
from eidos_factory.forge_broker.base import FileChange

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_DELTA_ID_RE = re.compile(r"\Adlt-[a-z0-9][a-z0-9-]*\Z")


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
