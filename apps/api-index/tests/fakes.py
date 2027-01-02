"""Test-only in-memory ApiIndexRepository fake mirroring PostgreSQL constraints (never shipped in src/)."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from factory_core.db.types import (
    ApiTokenRecord,
    AuditEventRecord,
    CredentialAuthKind,
    CredentialInUseError,
    DiscoveryForgeKind,
    DiscoverySourceRecord,
    ForgeCredentialRecord,
    ForgeKind,
    IndexJobRecord,
    JobStateConflictError,
    JobStatus,
    QueueStats,
    RepoRecord,
    RepoUpsertInput,
    ServerSettingsRecord,
    SnapshotCreate,
    SnapshotRecord,
    TokenRole,
    TokenScopeMode,
    TriggerSource,
    _utc_now,
    ensure_utc,
    normalize_repo_slug,
    truncate_error_message,
    validate_credential_auth_kind,
    validate_credential_forge,
    validate_credential_name,
    validate_discovery_bounds,
    validate_discovery_forge,
    validate_forge,
    validate_job_status,
    validate_org_or_group,
    validate_repo_bounds,
    validate_safe_regex,
    validate_server_settings_bounds,
    validate_token_policy,
    validate_topic_filter,
    validate_trigger_source,
)


class InMemoryApiIndexRepository:
    """In-memory ApiIndexRepository test double with exact PostgreSQL constraint parity."""

    def __init__(self, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self._clock = clock
        self._healthy: bool = True
        self._settings: ServerSettingsRecord | None = None

        self._repo_seq: int = 0
        self._repos: dict[int, RepoRecord] = {}
        self._repos_by_key: dict[tuple[str, str], int] = {}

        self._snapshot_seq: int = 0
        self._snapshots: dict[int, SnapshotRecord] = {}

        self._job_seq: int = 0
        self._jobs: dict[int, IndexJobRecord] = {}

        self._token_seq: int = 0
        self._tokens: dict[int, ApiTokenRecord] = {}
        self._tokens_by_hash: dict[str, int] = {}

        self._audit_seq: int = 0
        self._audits: list[AuditEventRecord] = []

        self._cred_seq: int = 0
        self._credentials: dict[int, ForgeCredentialRecord] = {}
        self._credentials_by_name: dict[str, int] = {}

        self._discovery_seq: int = 0
        self._discovery_sources: dict[int, DiscoverySourceRecord] = {}
        self._discovery_by_key: dict[tuple[str, str], int] = {}

    def _now(self) -> datetime:
        return ensure_utc(self._clock()) or _utc_now()

    def _validate_profile(
        self,
        *,
        credential_profile_id: int | None,
        forge: str,
        label: str,
    ) -> None:
        if credential_profile_id is None:
            return
        prof = self._credentials.get(credential_profile_id)
        if prof is None:
            raise ValueError(f"Credential profile {credential_profile_id} not found.")
        if prof.forge != forge:
            raise ValueError(
                f"Credential profile {credential_profile_id} forge '{prof.forge}' does not match {label} forge '{forge}'."
            )

    @staticmethod
    def _check_profile_exclusivity(
        *,
        credential_profile_id: int | None,
        token_env: str | None,
        github_app_id: int | None = None,
        github_app_installation_id: int | None = None,
        github_app_private_key_env: str | None = None,
        github_app_private_key_file: str | None = None,
    ) -> None:
        if credential_profile_id is not None and any(
            val is not None
            for val in (
                token_env,
                github_app_id,
                github_app_installation_id,
                github_app_private_key_env,
                github_app_private_key_file,
            )
        ):
            raise ValueError("credential_profile_id cannot be combined with inline token_env or github_app_* fields.")

    def set_healthy(self, healthy: bool) -> None:
        """Toggle health probe response for readiness degradation tests."""
        self._healthy = healthy

    async def check_health(self) -> bool:
        return self._healthy

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        """Snapshot and restore in-memory state on exception to mirror atomic PostgreSQL transactions."""
        snap = (
            self._settings,
            self._repo_seq,
            dict(self._repos),
            dict(self._repos_by_key),
            self._snapshot_seq,
            dict(self._snapshots),
            self._job_seq,
            dict(self._jobs),
            self._token_seq,
            dict(self._tokens),
            dict(self._tokens_by_hash),
            self._audit_seq,
            list(self._audits),
            self._cred_seq,
            dict(self._credentials),
            dict(self._credentials_by_name),
            self._discovery_seq,
            dict(self._discovery_sources),
            dict(self._discovery_by_key),
        )
        try:
            yield
        except BaseException:
            (
                self._settings,
                self._repo_seq,
                self._repos,
                self._repos_by_key,
                self._snapshot_seq,
                self._snapshots,
                self._job_seq,
                self._jobs,
                self._token_seq,
                self._tokens,
                self._tokens_by_hash,
                self._audit_seq,
                self._audits,
                self._cred_seq,
                self._credentials,
                self._credentials_by_name,
                self._discovery_seq,
                self._discovery_sources,
                self._discovery_by_key,
            ) = snap
            raise

    # --- Server Settings ---

    async def get_server_settings(self) -> ServerSettingsRecord | None:
        return self._settings

    async def update_server_settings(
        self,
        *,
        enable_embeddings: bool | None = None,
        default_history_depth: int | None = None,
        default_max_snapshots: int | None = None,
        default_poll_interval_seconds: int | None = None,
        public_api_url: str | None = None,
        clear_public_api_url: bool = False,
        default_rate_limit_rpm: int | None = None,
        presigned_redirect_enabled: bool | None = None,
        presigned_ttl_seconds: int | None = None,
        portal_enabled: bool | None = None,
    ) -> ServerSettingsRecord:
        validate_server_settings_bounds(
            default_history_depth=default_history_depth,
            default_max_snapshots=default_max_snapshots,
            default_poll_interval_seconds=default_poll_interval_seconds,
            default_rate_limit_rpm=default_rate_limit_rpm,
            presigned_ttl_seconds=presigned_ttl_seconds,
        )
        now = self._now()
        base = self._settings or ServerSettingsRecord(
            id=1,
            enable_embeddings=True,
            default_history_depth=500,
            default_max_snapshots=5,
            default_poll_interval_seconds=300,
            public_api_url=None,
            default_rate_limit_rpm=120,
            presigned_redirect_enabled=False,
            presigned_ttl_seconds=300,
            updated_at=now,
            portal_enabled=False,
        )
        resolved_public_url = (
            None if clear_public_api_url else (public_api_url if public_api_url is not None else base.public_api_url)
        )
        self._settings = ServerSettingsRecord(
            id=1,
            enable_embeddings=base.enable_embeddings if enable_embeddings is None else enable_embeddings,
            default_history_depth=(
                base.default_history_depth if default_history_depth is None else default_history_depth
            ),
            default_max_snapshots=(
                base.default_max_snapshots if default_max_snapshots is None else default_max_snapshots
            ),
            default_poll_interval_seconds=(
                base.default_poll_interval_seconds
                if default_poll_interval_seconds is None
                else default_poll_interval_seconds
            ),
            public_api_url=resolved_public_url,
            default_rate_limit_rpm=(
                base.default_rate_limit_rpm if default_rate_limit_rpm is None else default_rate_limit_rpm
            ),
            presigned_redirect_enabled=(
                base.presigned_redirect_enabled if presigned_redirect_enabled is None else presigned_redirect_enabled
            ),
            presigned_ttl_seconds=(
                base.presigned_ttl_seconds if presigned_ttl_seconds is None else presigned_ttl_seconds
            ),
            updated_at=now,
            portal_enabled=base.portal_enabled if portal_enabled is None else portal_enabled,
        )
        return self._settings

    # --- Repositories ---

    async def create_repo(
        self,
        *,
        forge: ForgeKind,
        slug: str,
        default_branch: str = "main",
        tracked_branches: Sequence[str] | None = None,
        clone_url: str | None = None,
        token_env: str | None = None,
        webhook_secret_env: str | None = None,
        enabled: bool = True,
        index_enabled: bool = True,
        portal_enabled: bool | None = None,
        history_depth: int | None = None,
        max_snapshots: int | None = None,
        poll_interval_seconds: int | None = None,
        github_app_id: int | None = None,
        github_app_installation_id: int | None = None,
        github_app_private_key_env: str | None = None,
        github_app_private_key_file: str | None = None,
        credential_profile_id: int | None = None,
        discovery_source_id: int | None = None,
    ) -> RepoRecord:
        from factory_core.security import validate_tracked_branches

        valid_forge = validate_forge(forge)
        norm_slug = normalize_repo_slug(slug)
        norm_default = default_branch.strip() or "main"
        norm_tracked = validate_tracked_branches(tracked_branches, default_branch=norm_default)
        validate_repo_bounds(
            history_depth=history_depth,
            max_snapshots=max_snapshots,
            poll_interval_seconds=poll_interval_seconds,
        )
        self._check_profile_exclusivity(
            credential_profile_id=credential_profile_id,
            token_env=token_env,
            github_app_id=github_app_id,
            github_app_installation_id=github_app_installation_id,
            github_app_private_key_env=github_app_private_key_env,
            github_app_private_key_file=github_app_private_key_file,
        )
        self._validate_profile(
            credential_profile_id=credential_profile_id,
            forge=valid_forge,
            label="repository",
        )
        key = (valid_forge, norm_slug)
        if key in self._repos_by_key:
            raise ValueError(f"Repository '{valid_forge}:{norm_slug}' already exists.")
        self._repo_seq += 1
        now = self._now()
        record = RepoRecord(
            id=self._repo_seq,
            forge=valid_forge,
            slug=norm_slug,
            default_branch=norm_default,
            tracked_branches=norm_tracked,
            clone_url=clone_url,
            token_env=token_env,
            webhook_secret_env=webhook_secret_env,
            enabled=enabled,
            index_enabled=index_enabled,
            history_depth=history_depth,
            max_snapshots=max_snapshots,
            poll_interval_seconds=poll_interval_seconds,
            last_polled_at=None,
            last_remote_sha=None,
            branch_heads={},
            poll_failure_count=0,
            next_poll_at=None,
            created_at=now,
            updated_at=now,
            portal_enabled=portal_enabled,
            github_app_id=github_app_id,
            github_app_installation_id=github_app_installation_id,
            github_app_private_key_env=github_app_private_key_env,
            github_app_private_key_file=github_app_private_key_file,
            credential_profile_id=credential_profile_id,
            discovery_source_id=discovery_source_id,
        )
        self._repos[record.id] = record
        self._repos_by_key[key] = record.id
        return record

    async def upsert_repo(self, item: RepoUpsertInput) -> tuple[RepoRecord, bool]:
        from factory_core.security import validate_tracked_branches

        valid_forge = validate_forge(item.forge)
        norm_slug = normalize_repo_slug(item.slug)
        norm_default = item.default_branch.strip() or "main"
        explicit_tracked = (
            validate_tracked_branches(item.tracked_branches, default_branch=norm_default)
            if item.tracked_branches is not None
            else None
        )
        validate_repo_bounds(
            history_depth=item.history_depth,
            max_snapshots=item.max_snapshots,
            poll_interval_seconds=item.poll_interval_seconds,
        )
        self._check_profile_exclusivity(
            credential_profile_id=item.credential_profile_id,
            token_env=item.token_env,
            github_app_id=item.github_app_id,
            github_app_installation_id=item.github_app_installation_id,
            github_app_private_key_env=item.github_app_private_key_env,
            github_app_private_key_file=item.github_app_private_key_file,
        )
        self._validate_profile(
            credential_profile_id=item.credential_profile_id,
            forge=valid_forge,
            label="repository",
        )
        key = (valid_forge, norm_slug)
        existing_id = self._repos_by_key.get(key)
        if existing_id is None:
            created = await self.create_repo(
                forge=valid_forge,
                slug=norm_slug,
                default_branch=norm_default,
                tracked_branches=explicit_tracked if explicit_tracked is not None else (norm_default,),
                clone_url=item.clone_url,
                token_env=item.token_env,
                webhook_secret_env=item.webhook_secret_env,
                enabled=item.enabled,
                index_enabled=item.index_enabled,
                portal_enabled=item.portal_enabled,
                history_depth=item.history_depth,
                max_snapshots=item.max_snapshots,
                poll_interval_seconds=item.poll_interval_seconds,
                github_app_id=item.github_app_id,
                github_app_installation_id=item.github_app_installation_id,
                github_app_private_key_env=item.github_app_private_key_env,
                github_app_private_key_file=item.github_app_private_key_file,
                credential_profile_id=item.credential_profile_id,
            )
            return created, True
        existing = self._repos[existing_id]
        if explicit_tracked is not None:
            next_tracked = explicit_tracked
        elif not existing.tracked_branches or existing.tracked_branches == (existing.default_branch,):
            next_tracked = (norm_default,)
        else:
            next_tracked = existing.tracked_branches
        updated = replace(
            existing,
            default_branch=norm_default,
            tracked_branches=next_tracked,
            clone_url=item.clone_url,
            token_env=item.token_env if item.update_auth else existing.token_env,
            webhook_secret_env=item.webhook_secret_env,
            enabled=item.enabled,
            index_enabled=item.index_enabled,
            portal_enabled=item.portal_enabled,
            history_depth=item.history_depth,
            max_snapshots=item.max_snapshots,
            poll_interval_seconds=item.poll_interval_seconds,
            github_app_id=item.github_app_id if item.update_auth else existing.github_app_id,
            github_app_installation_id=(
                item.github_app_installation_id if item.update_auth else existing.github_app_installation_id
            ),
            github_app_private_key_env=(
                item.github_app_private_key_env if item.update_auth else existing.github_app_private_key_env
            ),
            github_app_private_key_file=(
                item.github_app_private_key_file if item.update_auth else existing.github_app_private_key_file
            ),
            credential_profile_id=item.credential_profile_id if item.update_auth else existing.credential_profile_id,
            updated_at=self._now(),
        )
        self._repos[existing_id] = updated
        return updated, False

    async def bulk_upsert_repos(self, items: Sequence[RepoUpsertInput]) -> list[tuple[RepoRecord, bool]]:
        deduped: dict[tuple[str, str], RepoUpsertInput] = {}
        for item in items:
            valid_forge = validate_forge(item.forge)
            norm_slug = normalize_repo_slug(item.slug)
            validate_repo_bounds(
                history_depth=item.history_depth,
                max_snapshots=item.max_snapshots,
                poll_interval_seconds=item.poll_interval_seconds,
            )
            deduped[(valid_forge, norm_slug)] = item
        results: list[tuple[RepoRecord, bool]] = []
        for item in deduped.values():
            results.append(await self.upsert_repo(item))
        return results

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        return self._repos.get(repo_id)

    async def get_repo_by_forge_slug(self, forge: ForgeKind, slug: str) -> RepoRecord | None:
        valid_forge = validate_forge(forge)
        norm_slug = normalize_repo_slug(slug)
        repo_id = self._repos_by_key.get((valid_forge, norm_slug))
        return self._repos.get(repo_id) if repo_id is not None else None

    def _filter_repos(
        self,
        *,
        enabled_only: bool = False,
        enabled: bool | None = None,
        forge: ForgeKind | None = None,
        repo_ids: Sequence[int] | None = None,
        search: str | None = None,
    ) -> list[RepoRecord]:
        if repo_ids is not None and len(repo_ids) == 0:
            return []
        valid_forge = validate_forge(forge) if forge is not None else None
        effective_enabled = enabled if enabled is not None else (True if enabled_only else None)
        allowed_ids = set(repo_ids) if repo_ids is not None else None
        needle = search.strip().lower() if search and search.strip() else None
        rows = sorted(self._repos.values(), key=lambda r: r.id)
        filtered: list[RepoRecord] = []
        for repo in rows:
            if effective_enabled is not None and repo.enabled is not effective_enabled:
                continue
            if valid_forge is not None and repo.forge != valid_forge:
                continue
            if allowed_ids is not None and repo.id not in allowed_ids:
                continue
            if needle is not None and needle not in repo.slug.lower():
                continue
            filtered.append(repo)
        return filtered

    async def list_repos(
        self,
        *,
        enabled_only: bool = False,
        enabled: bool | None = None,
        forge: ForgeKind | None = None,
        repo_ids: Sequence[int] | None = None,
        search: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[RepoRecord]:
        filtered = self._filter_repos(
            enabled_only=enabled_only,
            enabled=enabled,
            forge=forge,
            repo_ids=repo_ids,
            search=search,
        )
        return filtered[offset : offset + limit]

    async def count_repos(
        self,
        *,
        enabled_only: bool = False,
        enabled: bool | None = None,
        forge: ForgeKind | None = None,
        repo_ids: Sequence[int] | None = None,
        search: str | None = None,
    ) -> int:
        return len(
            self._filter_repos(
                enabled_only=enabled_only,
                enabled=enabled,
                forge=forge,
                repo_ids=repo_ids,
                search=search,
            )
        )

    async def get_repo_slugs_by_ids(self, repo_ids: Sequence[int]) -> dict[int, str]:
        return {int(rid): self._repos[int(rid)].slug for rid in repo_ids if int(rid) in self._repos}

    async def update_repo(
        self,
        repo_id: int,
        *,
        default_branch: str | None = None,
        tracked_branches: Sequence[str] | None = None,
        clear_tracked_branches: bool = False,
        clone_url: str | None = None,
        clear_clone_url: bool = False,
        token_env: str | None = None,
        clear_token_env: bool = False,
        webhook_secret_env: str | None = None,
        clear_webhook_secret_env: bool = False,
        enabled: bool | None = None,
        index_enabled: bool | None = None,
        portal_enabled: bool | None = None,
        clear_portal_enabled: bool = False,
        history_depth: int | None = None,
        clear_history_depth: bool = False,
        max_snapshots: int | None = None,
        clear_max_snapshots: bool = False,
        poll_interval_seconds: int | None = None,
        clear_poll_interval_seconds: bool = False,
        github_app_id: int | None = None,
        clear_github_app_id: bool = False,
        github_app_installation_id: int | None = None,
        clear_github_app_installation_id: bool = False,
        github_app_private_key_env: str | None = None,
        clear_github_app_private_key_env: bool = False,
        github_app_private_key_file: str | None = None,
        clear_github_app_private_key_file: bool = False,
        credential_profile_id: int | None = None,
        clear_credential_profile_id: bool = False,
    ) -> RepoRecord:
        from factory_core.security import validate_tracked_branches

        existing = self._repos.get(repo_id)
        if existing is None:
            raise KeyError(f"Repository {repo_id} not found.")
        validate_repo_bounds(
            history_depth=None if clear_history_depth else history_depth,
            max_snapshots=None if clear_max_snapshots else max_snapshots,
            poll_interval_seconds=None if clear_poll_interval_seconds else poll_interval_seconds,
        )
        next_default = existing.default_branch if default_branch is None else (default_branch.strip() or "main")
        if clear_tracked_branches:
            next_tracked: tuple[str, ...] = (next_default,)
        elif tracked_branches is not None:
            next_tracked = validate_tracked_branches(tracked_branches, default_branch=next_default)
        elif default_branch is not None and existing.tracked_branches == (existing.default_branch,):
            next_tracked = (next_default,)
        else:
            next_tracked = existing.tracked_branches
        next_token_env = None if clear_token_env else (token_env if token_env is not None else existing.token_env)
        next_app_id = (
            None if clear_github_app_id else (github_app_id if github_app_id is not None else existing.github_app_id)
        )
        next_inst_id = (
            None
            if clear_github_app_installation_id
            else (
                github_app_installation_id
                if github_app_installation_id is not None
                else existing.github_app_installation_id
            )
        )
        next_key_env = (
            None
            if clear_github_app_private_key_env
            else (
                github_app_private_key_env
                if github_app_private_key_env is not None
                else existing.github_app_private_key_env
            )
        )
        next_key_file = (
            None
            if clear_github_app_private_key_file
            else (
                github_app_private_key_file
                if github_app_private_key_file is not None
                else existing.github_app_private_key_file
            )
        )
        next_profile_id = (
            None
            if clear_credential_profile_id
            else (credential_profile_id if credential_profile_id is not None else existing.credential_profile_id)
        )
        self._check_profile_exclusivity(
            credential_profile_id=next_profile_id,
            token_env=next_token_env,
            github_app_id=next_app_id,
            github_app_installation_id=next_inst_id,
            github_app_private_key_env=next_key_env,
            github_app_private_key_file=next_key_file,
        )
        if not clear_credential_profile_id and credential_profile_id is not None:
            self._validate_profile(
                credential_profile_id=credential_profile_id,
                forge=existing.forge,
                label="repository",
            )
        updated = replace(
            existing,
            default_branch=next_default,
            tracked_branches=next_tracked,
            clone_url=None if clear_clone_url else (clone_url if clone_url is not None else existing.clone_url),
            token_env=next_token_env,
            webhook_secret_env=(
                None
                if clear_webhook_secret_env
                else (webhook_secret_env if webhook_secret_env is not None else existing.webhook_secret_env)
            ),
            enabled=existing.enabled if enabled is None else enabled,
            index_enabled=existing.index_enabled if index_enabled is None else index_enabled,
            portal_enabled=(
                None
                if clear_portal_enabled
                else (portal_enabled if portal_enabled is not None else existing.portal_enabled)
            ),
            history_depth=(
                None
                if clear_history_depth
                else (history_depth if history_depth is not None else existing.history_depth)
            ),
            max_snapshots=(
                None
                if clear_max_snapshots
                else (max_snapshots if max_snapshots is not None else existing.max_snapshots)
            ),
            poll_interval_seconds=(
                None
                if clear_poll_interval_seconds
                else (poll_interval_seconds if poll_interval_seconds is not None else existing.poll_interval_seconds)
            ),
            github_app_id=next_app_id,
            github_app_installation_id=next_inst_id,
            github_app_private_key_env=next_key_env,
            github_app_private_key_file=next_key_file,
            credential_profile_id=next_profile_id,
            updated_at=self._now(),
        )
        self._repos[repo_id] = updated
        return updated

    async def delete_repo(self, repo_id: int) -> bool:
        existing = self._repos.pop(repo_id, None)
        if existing is None:
            return False
        self._repos_by_key.pop((existing.forge, existing.slug), None)
        for snap_id in [sid for sid, snap in self._snapshots.items() if snap.repo_id == repo_id]:
            del self._snapshots[snap_id]
        for job_id in [jid for jid, job in self._jobs.items() if job.repo_id == repo_id]:
            del self._jobs[job_id]
        for tok_id, tok in list(self._tokens.items()):
            if repo_id in tok.repo_ids:
                self._tokens[tok_id] = replace(tok, repo_ids=tuple(rid for rid in tok.repo_ids if rid != repo_id))
        return True

    # --- Snapshots (Read + Test-Only Seeder) ---

    async def commit_snapshot(
        self,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool = True,
    ) -> SnapshotRecord:
        """Test-only helper to seed snapshots for read-only api-index endpoint tests."""
        if snapshot.repo_id not in self._repos:
            raise KeyError(f"Repository {snapshot.repo_id} not found.")
        built_at = ensure_utc(snapshot.built_at) or self._now()
        if update_latest:
            for sid, existing in list(self._snapshots.items()):
                if existing.repo_id == snapshot.repo_id and existing.branch == snapshot.branch and existing.is_latest:
                    self._snapshots[sid] = replace(existing, is_latest=False)

        self._snapshot_seq += 1
        record = SnapshotRecord(
            id=self._snapshot_seq,
            repo_id=snapshot.repo_id,
            commit_sha=snapshot.commit_sha,
            branch=snapshot.branch,
            schema_version=snapshot.schema_version,
            embedding_schema_version=snapshot.embedding_schema_version,
            uncompressed_sha256=snapshot.uncompressed_sha256,
            uncompressed_bytes=snapshot.uncompressed_bytes,
            zstd_object_key=snapshot.zstd_object_key,
            zstd_sha256=snapshot.zstd_sha256,
            zstd_bytes=snapshot.zstd_bytes,
            gzip_object_key=snapshot.gzip_object_key,
            gzip_sha256=snapshot.gzip_sha256,
            gzip_bytes=snapshot.gzip_bytes,
            has_embeddings=snapshot.has_embeddings,
            embedding_warning=snapshot.embedding_warning,
            is_latest=update_latest,
            built_at=built_at,
            build_duration_ms=snapshot.build_duration_ms,
            portal_prefix=snapshot.portal_prefix,
            portal_built_at=ensure_utc(snapshot.portal_built_at),
            portal_warning=snapshot.portal_warning,
        )
        self._snapshots[record.id] = record
        return record

    async def get_snapshot(self, snapshot_id: int) -> SnapshotRecord | None:
        return self._snapshots.get(snapshot_id)

    async def get_latest_snapshot(
        self,
        repo_id: int,
        *,
        branch: str | None = None,
        schema_version: str | None = None,
    ) -> SnapshotRecord | None:
        target_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        if target_branch is None:
            repo = self._repos.get(repo_id)
            target_branch = repo.default_branch if repo is not None else "main"
        if schema_version is None:
            for snap in self._snapshots.values():
                if snap.repo_id == repo_id and snap.branch == target_branch and snap.is_latest:
                    return snap
            return None
        matches = [
            snap
            for snap in self._snapshots.values()
            if snap.repo_id == repo_id and snap.branch == target_branch and snap.schema_version == schema_version
        ]
        if not matches:
            return None
        matches.sort(key=lambda s: (s.is_latest, s.built_at, s.id), reverse=True)
        return matches[0]

    async def get_snapshot_by_sha(
        self,
        repo_id: int,
        commit_sha: str,
        *,
        branch: str | None = None,
        schema_version: str | None = None,
        embedding_schema_version: str | None = None,
    ) -> SnapshotRecord | None:
        clean_sha = commit_sha.strip().lower()
        target_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        matches = [
            snap
            for snap in self._snapshots.values()
            if snap.repo_id == repo_id
            and snap.commit_sha.lower() == clean_sha
            and (target_branch is None or snap.branch == target_branch)
            and (schema_version is None or snap.schema_version == schema_version)
            and (embedding_schema_version is None or snap.embedding_schema_version == embedding_schema_version)
        ]
        if not matches:
            return None
        repo = self._repos.get(repo_id)
        default_branch = repo.default_branch if repo is not None else None
        matches.sort(
            key=lambda s: (
                1 if (target_branch is None and default_branch is not None and s.branch == default_branch) else 0,
                s.is_latest,
                s.built_at,
                s.id,
            ),
            reverse=True,
        )
        return matches[0]

    async def list_snapshots(
        self,
        repo_id: int,
        *,
        branch: str | None = None,
        has_portal: bool | None = None,
        limit: int = 50,
    ) -> list[SnapshotRecord]:
        clean_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        clamped_limit = max(1, min(100, int(limit)))
        rows = [
            s
            for s in self._snapshots.values()
            if s.repo_id == repo_id
            and (clean_branch is None or s.branch == clean_branch)
            and (has_portal is None or (bool(s.portal_prefix and s.portal_prefix.strip()) is has_portal))
        ]
        rows.sort(key=lambda s: (s.built_at, s.id), reverse=True)
        return rows[:clamped_limit]

    async def count_indexed_repos(self) -> int:
        return len({snap.repo_id for snap in self._snapshots.values() if snap.is_latest})

    async def get_latest_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, SnapshotRecord]:
        target_ids = set(repo_ids)
        if not target_ids:
            return {}
        out: dict[int, SnapshotRecord] = {}
        for snap in self._snapshots.values():
            repo = self._repos.get(snap.repo_id)
            if (
                snap.is_latest
                and snap.repo_id in target_ids
                and repo is not None
                and snap.branch == repo.default_branch
            ):
                out[snap.repo_id] = snap
        return out

    async def get_branch_latest_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, list[SnapshotRecord]]:
        target_ids = set(repo_ids)
        if not target_ids:
            return {}
        grouped: dict[int, list[SnapshotRecord]] = {rid: [] for rid in sorted(target_ids)}
        for snap in self._snapshots.values():
            if snap.is_latest and snap.repo_id in target_ids:
                grouped.setdefault(snap.repo_id, []).append(snap)
        for items in grouped.values():
            items.sort(key=lambda s: s.branch)
        return grouped

    async def list_snapshots_for_repos(
        self,
        repo_ids: Sequence[int],
        *,
        max_per_repo: Mapping[int, int] | None = None,
        default_limit: int = 5,
        exclude_snapshot_ids: Collection[int] | None = None,
        branch: str | None = None,
        schema_version: str | None = None,
    ) -> dict[int, list[SnapshotRecord]]:
        unique_ids = sorted(set(int(rid) for rid in repo_ids))
        if not unique_ids:
            return {}
        excluded = {int(sid) for sid in exclude_snapshot_ids} if exclude_snapshot_ids else set()
        clean_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        clamped_default = max(1, min(100, int(default_limit)))
        grouped: dict[int, list[SnapshotRecord]] = {rid: [] for rid in unique_ids}
        for snap in self._snapshots.values():
            if (
                snap.repo_id in grouped
                and snap.id not in excluded
                and (clean_branch is None or snap.branch == clean_branch)
                and (schema_version is None or snap.schema_version == schema_version)
            ):
                grouped[snap.repo_id].append(snap)
        for rid in unique_ids:
            limit = (
                max(1, min(100, int(max_per_repo[rid])))
                if max_per_repo is not None and rid in max_per_repo
                else clamped_default
            )
            repo = self._repos.get(rid)
            default_branch = repo.default_branch if repo is not None else None
            ranked = sorted(
                grouped[rid],
                key=lambda s: (
                    s.is_latest,
                    1 if (default_branch is not None and s.branch == default_branch) else 0,
                    s.built_at,
                    s.id,
                ),
                reverse=True,
            )
            selected = ranked[:limit]
            selected.sort(key=lambda s: (s.built_at, s.id), reverse=True)
            grouped[rid] = selected
        return grouped

    async def count_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, int]:
        unique_ids = sorted(set(repo_ids))
        if not unique_ids:
            return {}
        counts = {rid: 0 for rid in unique_ids}
        for snap in self._snapshots.values():
            if snap.repo_id in counts:
                counts[snap.repo_id] += 1
        return counts

    # --- Index Jobs ---

    def _find_queued_job_for_repo(self, repo_id: int, branch: str) -> IndexJobRecord | None:
        for job in self._jobs.values():
            if job.repo_id == repo_id and job.branch == branch and job.status == "queued":
                return job
        return None

    async def enqueue_job(
        self,
        repo_id: int,
        *,
        requested_sha: str | None = None,
        branch: str | None = None,
        trigger_source: TriggerSource = "admin",
        priority: int = 100,
        max_attempts: int = 3,
        run_after: datetime | None = None,
    ) -> IndexJobRecord:
        repo = self._repos.get(repo_id)
        if repo is None:
            raise KeyError(f"Repository {repo_id} not found.")
        valid_source = validate_trigger_source(trigger_source)
        if not (1 <= max_attempts <= 20):
            raise ValueError("max_attempts must be between 1 and 20.")
        now = self._now()
        target_branch = (branch or repo.default_branch).strip() or repo.default_branch
        target_run_after = ensure_utc(run_after) or now

        existing = self._find_queued_job_for_repo(repo_id, target_branch)
        if existing is not None:
            updated = replace(
                existing,
                requested_sha=requested_sha,
                trigger_source=valid_source,
                priority=min(existing.priority, priority),
                attempts=0,
                max_attempts=max_attempts,
                run_after=min(existing.run_after, target_run_after),
                error_message=None,
                updated_at=now,
            )
            self._jobs[existing.id] = updated
            return updated

        self._job_seq += 1
        job = IndexJobRecord(
            id=self._job_seq,
            repo_id=repo_id,
            requested_sha=requested_sha,
            branch=target_branch,
            trigger_source=valid_source,
            status="queued",
            priority=priority,
            attempts=0,
            max_attempts=max_attempts,
            run_after=target_run_after,
            worker_id=None,
            lease_expires_at=None,
            started_at=None,
            finished_at=None,
            snapshot_id=None,
            error_message=None,
            created_at=now,
            updated_at=now,
        )
        self._jobs[job.id] = job
        return job

    async def get_job(self, job_id: int) -> IndexJobRecord | None:
        return self._jobs.get(job_id)

    async def list_jobs(
        self,
        *,
        repo_id: int | None = None,
        status: JobStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[IndexJobRecord]:
        if status is not None:
            validate_job_status(status)
        rows = sorted(self._jobs.values(), key=lambda j: (j.created_at, j.id), reverse=True)
        filtered = [
            j for j in rows if (repo_id is None or j.repo_id == repo_id) and (status is None or j.status == status)
        ]
        return filtered[offset : offset + limit]

    async def count_jobs(
        self,
        *,
        repo_id: int | None = None,
        status: JobStatus | None = None,
    ) -> int:
        if status is not None:
            validate_job_status(status)
        return sum(
            1
            for j in self._jobs.values()
            if (repo_id is None or j.repo_id == repo_id) and (status is None or j.status == status)
        )

    async def get_active_jobs_for_repos(self, repo_ids: Sequence[int]) -> dict[int, list[IndexJobRecord]]:
        unique_ids = sorted(set(int(rid) for rid in repo_ids))
        if not unique_ids:
            return {}
        target_ids = set(unique_ids)
        grouped: dict[int, list[IndexJobRecord]] = {rid: [] for rid in unique_ids}
        for job in self._jobs.values():
            if job.repo_id in target_ids and job.status in ("running", "queued"):
                grouped.setdefault(job.repo_id, []).append(job)
        for jobs in grouped.values():
            jobs.sort(key=lambda j: (0 if j.status == "running" else 1, j.priority, j.id))
        return grouped

    async def retry_job(self, job_id: int) -> IndexJobRecord:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Index job {job_id} not found.")
        if job.status not in ("failed", "cancelled"):
            raise JobStateConflictError(
                f"Job {job_id} in state '{job.status}' cannot be retried; only failed or cancelled jobs may be retried."
            )
        return await self.enqueue_job(
            job.repo_id,
            requested_sha=job.requested_sha,
            branch=job.branch,
            trigger_source="admin",
            priority=job.priority,
            max_attempts=job.max_attempts,
        )

    async def cancel_job(self, job_id: int, *, reason: str = "Cancelled by admin") -> IndexJobRecord:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Index job {job_id} not found.")
        if job.status not in ("queued", "running"):
            raise JobStateConflictError(f"Job {job_id} in state '{job.status}' cannot be cancelled.")
        now = self._now()
        updated = replace(
            job,
            status="cancelled",
            finished_at=now,
            lease_expires_at=None,
            error_message=truncate_error_message(reason),
            updated_at=now,
        )
        self._jobs[job_id] = updated
        return updated

    async def get_queue_stats(self) -> QueueStats:
        now = self._now()
        counts = {"queued": 0, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0}
        for job in self._jobs.values():
            counts[job.status] = counts.get(job.status, 0) + 1
        active_tokens = sum(
            1
            for tok in self._tokens.values()
            if tok.revoked_at is None and (tok.expires_at is None or tok.expires_at > now)
        )
        return QueueStats(
            repos_total=len(self._repos),
            repos_enabled=sum(1 for r in self._repos.values() if r.enabled),
            snapshots_total=len(self._snapshots),
            active_tokens=active_tokens,
            jobs_queued=counts["queued"],
            jobs_running=counts["running"],
            jobs_succeeded=counts["succeeded"],
            jobs_failed=counts["failed"],
            jobs_cancelled=counts["cancelled"],
        )

    # --- API Tokens ---

    async def create_api_token(
        self,
        *,
        name: str,
        token_prefix: str,
        token_hash: str,
        role: TokenRole,
        scope_mode: TokenScopeMode = "all_repos",
        repo_ids: Sequence[int] = (),
        rate_limit_rpm: int | None = None,
        expires_at: datetime | None = None,
        created_by: str = "admin",
    ) -> ApiTokenRecord:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Token name must not be empty.")
        valid_role, valid_scope, clean_hash = validate_token_policy(
            role=role,
            scope_mode=scope_mode,
            token_hash=token_hash,
            rate_limit_rpm=rate_limit_rpm,
        )
        if clean_hash in self._tokens_by_hash:
            raise ValueError("An API token with this hash already exists.")
        unique_repo_ids = tuple(sorted(set(repo_ids))) if valid_scope == "selected_repos" else ()
        for rid in unique_repo_ids:
            if rid not in self._repos:
                raise KeyError(f"Repository {rid} not found.")
        self._token_seq += 1
        now = self._now()
        record = ApiTokenRecord(
            id=self._token_seq,
            name=clean_name,
            token_prefix=token_prefix,
            token_hash=clean_hash,
            role=valid_role,
            scope_mode=valid_scope,
            repo_ids=unique_repo_ids,
            rate_limit_rpm=rate_limit_rpm,
            expires_at=ensure_utc(expires_at),
            revoked_at=None,
            last_used_at=None,
            created_by=created_by.strip() or "admin",
            created_at=now,
        )
        self._tokens[record.id] = record
        self._tokens_by_hash[clean_hash] = record.id
        return record

    async def get_api_token(self, token_id: int) -> ApiTokenRecord | None:
        return self._tokens.get(token_id)

    async def get_api_token_by_hash(self, token_hash: str) -> ApiTokenRecord | None:
        token_id = self._tokens_by_hash.get(token_hash.strip().lower())
        return self._tokens.get(token_id) if token_id is not None else None

    async def list_api_tokens(
        self,
        *,
        include_revoked: bool = True,
        limit: int = 200,
        offset: int = 0,
    ) -> list[ApiTokenRecord]:
        rows = sorted(self._tokens.values(), key=lambda t: (t.created_at, t.id), reverse=True)
        if not include_revoked:
            rows = [t for t in rows if t.revoked_at is None]
        return rows[offset : offset + limit]

    async def count_api_tokens(
        self,
        *,
        include_revoked: bool = True,
    ) -> int:
        if include_revoked:
            return len(self._tokens)
        return sum(1 for t in self._tokens.values() if t.revoked_at is None)

    async def revoke_api_token(
        self,
        token_id: int,
        *,
        revoked_at: datetime | None = None,
    ) -> ApiTokenRecord | None:
        existing = self._tokens.get(token_id)
        if existing is None:
            return None
        if existing.revoked_at is not None:
            return existing
        when = ensure_utc(revoked_at) or self._now()
        updated = replace(existing, revoked_at=when)
        self._tokens[token_id] = updated
        return updated

    async def touch_token_last_used(
        self,
        token_id: int,
        *,
        used_at: datetime | None = None,
    ) -> None:
        existing = self._tokens.get(token_id)
        if existing is None:
            return
        when = ensure_utc(used_at) or self._now()
        self._tokens[token_id] = replace(existing, last_used_at=when)

    # --- Audit Events ---

    async def append_audit_event(
        self,
        *,
        actor: str,
        action: str,
        target_type: str,
        target_id: str,
        details: Mapping[str, Any] | None = None,
    ) -> AuditEventRecord:
        self._audit_seq += 1
        record = AuditEventRecord(
            id=self._audit_seq,
            actor=actor.strip() or "system",
            action=action.strip(),
            target_type=target_type.strip(),
            target_id=str(target_id),
            details=dict(details) if details else {},
            created_at=self._now(),
        )
        self._audits.append(record)
        return record

    async def list_audit_events(
        self,
        *,
        actor: str | None = None,
        target_type: str | None = None,
        action: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AuditEventRecord]:
        actor_needle = actor.strip().lower() if actor and actor.strip() else None
        rows = sorted(self._audits, key=lambda e: (e.created_at, e.id), reverse=True)
        filtered = [
            ev
            for ev in rows
            if (actor_needle is None or actor_needle in ev.actor.lower())
            and (target_type is None or ev.target_type == target_type)
            and (action is None or ev.action == action)
        ]
        return filtered[offset : offset + limit]

    async def count_audit_events(
        self,
        *,
        actor: str | None = None,
        target_type: str | None = None,
        action: str | None = None,
    ) -> int:
        actor_needle = actor.strip().lower() if actor and actor.strip() else None
        return sum(
            1
            for ev in self._audits
            if (actor_needle is None or actor_needle in ev.actor.lower())
            and (target_type is None or ev.target_type == target_type)
            and (action is None or ev.action == action)
        )

    # --- Forge Credential Profiles ---

    async def create_forge_credential(
        self,
        *,
        name: str,
        forge: DiscoveryForgeKind,
        auth_kind: CredentialAuthKind,
        api_base_url: str | None = None,
        token_env: str | None = None,
        github_app_id: int | None = None,
        github_app_installation_id: int | None = None,
        github_app_private_key_env: str | None = None,
        github_app_private_key_file: str | None = None,
    ) -> ForgeCredentialRecord:
        clean_name = validate_credential_name(name)
        valid_forge = validate_credential_forge(forge)
        valid_kind = validate_credential_auth_kind(auth_kind)
        if clean_name in self._credentials_by_name:
            raise ValueError(f"Credential profile '{clean_name}' already exists.")
        now = self._now()
        self._cred_seq += 1
        record = ForgeCredentialRecord(
            id=self._cred_seq,
            name=clean_name,
            forge=valid_forge,
            auth_kind=valid_kind,
            api_base_url=api_base_url,
            token_env=token_env,
            github_app_id=github_app_id,
            github_app_installation_id=github_app_installation_id,
            github_app_private_key_env=github_app_private_key_env,
            github_app_private_key_file=github_app_private_key_file,
            created_at=now,
            updated_at=now,
        )
        self._credentials[record.id] = record
        self._credentials_by_name[clean_name] = record.id
        return record

    async def get_forge_credential(self, credential_id: int) -> ForgeCredentialRecord | None:
        return self._credentials.get(credential_id)

    async def list_forge_credentials(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        auth_kind: CredentialAuthKind | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[ForgeCredentialRecord]:
        rows = sorted(self._credentials.values(), key=lambda c: c.id)
        if forge is not None:
            valid_forge = validate_credential_forge(forge)
            rows = [c for c in rows if c.forge == valid_forge]
        if auth_kind is not None:
            valid_kind = validate_credential_auth_kind(auth_kind)
            rows = [c for c in rows if c.auth_kind == valid_kind]
        return rows[offset : offset + limit]

    async def count_forge_credentials(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        auth_kind: CredentialAuthKind | None = None,
    ) -> int:
        valid_forge = validate_credential_forge(forge) if forge is not None else None
        valid_kind = validate_credential_auth_kind(auth_kind) if auth_kind is not None else None
        return sum(
            1
            for c in self._credentials.values()
            if (valid_forge is None or c.forge == valid_forge) and (valid_kind is None or c.auth_kind == valid_kind)
        )

    async def get_forge_credential_usage_counts(self, credential_ids: Sequence[int]) -> dict[int, tuple[int, int]]:
        unique_ids = sorted({int(cid) for cid in credential_ids})
        if not unique_ids:
            return {}
        out: dict[int, tuple[int, int]] = {}
        for cid in unique_ids:
            repos_cnt = sum(1 for r in self._repos.values() if r.credential_profile_id == cid)
            sources_cnt = sum(1 for s in self._discovery_sources.values() if s.credential_profile_id == cid)
            out[cid] = (repos_cnt, sources_cnt)
        return out

    async def get_forge_credentials_by_ids(self, credential_ids: Sequence[int]) -> dict[int, ForgeCredentialRecord]:
        return {int(cid): self._credentials[int(cid)] for cid in credential_ids if int(cid) in self._credentials}

    async def update_forge_credential(
        self,
        credential_id: int,
        *,
        name: str | None = None,
        auth_kind: CredentialAuthKind | None = None,
        api_base_url: str | None = None,
        clear_api_base_url: bool = False,
        token_env: str | None = None,
        clear_token_env: bool = False,
        github_app_id: int | None = None,
        clear_github_app_id: bool = False,
        github_app_installation_id: int | None = None,
        clear_github_app_installation_id: bool = False,
        github_app_private_key_env: str | None = None,
        clear_github_app_private_key_env: bool = False,
        github_app_private_key_file: str | None = None,
        clear_github_app_private_key_file: bool = False,
        allowed_envs: Collection[str] | None = None,
        allowed_secret_file_dirs: Sequence[str | Path] | None = None,
        allow_private_host: bool = False,
        allow_loopback: bool = False,
    ) -> ForgeCredentialRecord:
        from factory_core.security import validate_forge_credential_profile

        existing = self._credentials.get(credential_id)
        if existing is None:
            raise KeyError(f"Credential profile {credential_id} not found.")
        next_name = existing.name if name is None else validate_credential_name(name)
        if next_name != existing.name and next_name in self._credentials_by_name:
            raise ValueError(f"Credential profile name '{next_name}' already exists.")
        next_kind = existing.auth_kind if auth_kind is None else validate_credential_auth_kind(auth_kind)
        merged_api_base = (
            None if clear_api_base_url else (api_base_url if api_base_url is not None else existing.api_base_url)
        )
        merged_token_env = None if clear_token_env else (token_env if token_env is not None else existing.token_env)
        merged_app_id = (
            None if clear_github_app_id else (github_app_id if github_app_id is not None else existing.github_app_id)
        )
        merged_install_id = (
            None
            if clear_github_app_installation_id
            else (
                github_app_installation_id
                if github_app_installation_id is not None
                else existing.github_app_installation_id
            )
        )
        merged_key_env = (
            None
            if clear_github_app_private_key_env
            else (
                github_app_private_key_env
                if github_app_private_key_env is not None
                else existing.github_app_private_key_env
            )
        )
        merged_key_file = (
            None
            if clear_github_app_private_key_file
            else (
                github_app_private_key_file
                if github_app_private_key_file is not None
                else existing.github_app_private_key_file
            )
        )
        norm_api_base, norm_token_env, app_cfg = validate_forge_credential_profile(
            forge=existing.forge,
            auth_kind=next_kind,
            api_base_url=merged_api_base,
            token_env=merged_token_env,
            app_id=merged_app_id,
            installation_id=merged_install_id,
            private_key_env=merged_key_env,
            private_key_file=merged_key_file,
            allowed_envs=allowed_envs,
            allowed_secret_file_dirs=allowed_secret_file_dirs,
            allow_private_host=allow_private_host,
            allow_loopback=allow_loopback,
        )
        updated = replace(
            existing,
            name=next_name,
            auth_kind=next_kind,
            api_base_url=norm_api_base,
            token_env=norm_token_env,
            github_app_id=app_cfg.app_id if app_cfg is not None else None,
            github_app_installation_id=app_cfg.installation_id if app_cfg is not None else None,
            github_app_private_key_env=app_cfg.private_key_env if app_cfg is not None else None,
            github_app_private_key_file=app_cfg.private_key_file if app_cfg is not None else None,
            updated_at=self._now(),
        )
        if next_name != existing.name:
            self._credentials_by_name.pop(existing.name, None)
            self._credentials_by_name[next_name] = credential_id
        self._credentials[credential_id] = updated
        return updated

    async def delete_forge_credential(self, credential_id: int) -> bool:
        existing = self._credentials.get(credential_id)
        if existing is None:
            return False
        repos_cnt = sum(1 for r in self._repos.values() if r.credential_profile_id == credential_id)
        sources_cnt = sum(1 for s in self._discovery_sources.values() if s.credential_profile_id == credential_id)
        if repos_cnt > 0 or sources_cnt > 0:
            raise CredentialInUseError(
                f"Credential profile {credential_id} is in use by {repos_cnt} repo(s) "
                f"and {sources_cnt} discovery source(s); reassign them before deleting."
            )
        self._credentials.pop(credential_id, None)
        self._credentials_by_name.pop(existing.name, None)
        return True

    # --- Discovery Sources ---

    async def create_discovery_source(
        self,
        *,
        forge: DiscoveryForgeKind,
        org_or_group: str,
        api_base_url: str | None = None,
        token_env: str | None = None,
        credential_profile_id: int | None = None,
        webhook_token_env: str | None = None,
        webhook_secret_env: str | None = None,
        require_eidos_dir: bool = True,
        topic_filter: Sequence[str] = (),
        include_regex: str | None = None,
        exclude_regex: str | None = None,
        default_index_enabled: bool = True,
        auto_provision_webhook: bool = False,
        sync_interval_seconds: int = 3600,
        enabled: bool = True,
    ) -> DiscoverySourceRecord:
        valid_forge = validate_discovery_forge(forge)
        norm_org = validate_org_or_group(valid_forge, org_or_group)
        topics = validate_topic_filter(list(topic_filter))
        clean_inc = validate_safe_regex(include_regex, label="include_regex")
        clean_exc = validate_safe_regex(exclude_regex, label="exclude_regex")
        validate_discovery_bounds(sync_interval_seconds=sync_interval_seconds)
        self._check_profile_exclusivity(credential_profile_id=credential_profile_id, token_env=token_env)
        self._validate_profile(
            credential_profile_id=credential_profile_id,
            forge=valid_forge,
            label="discovery source",
        )
        key = (valid_forge, norm_org)
        if key in self._discovery_by_key:
            raise ValueError(f"Discovery source '{valid_forge}:{norm_org}' already exists.")
        now = self._now()
        self._discovery_seq += 1
        record = DiscoverySourceRecord(
            id=self._discovery_seq,
            forge=valid_forge,
            org_or_group=norm_org,
            api_base_url=api_base_url,
            token_env=token_env,
            credential_profile_id=credential_profile_id,
            webhook_token_env=webhook_token_env,
            webhook_secret_env=webhook_secret_env,
            require_eidos_dir=require_eidos_dir,
            topic_filter=topics,
            include_regex=clean_inc,
            exclude_regex=clean_exc,
            default_index_enabled=default_index_enabled,
            auto_provision_webhook=auto_provision_webhook,
            sync_interval_seconds=sync_interval_seconds,
            enabled=enabled,
            next_sync_at=now if enabled and sync_interval_seconds > 0 else None,
            created_at=now,
            updated_at=now,
        )
        self._discovery_sources[record.id] = record
        self._discovery_by_key[key] = record.id
        return record

    async def get_discovery_source(self, source_id: int) -> DiscoverySourceRecord | None:
        return self._discovery_sources.get(source_id)

    async def list_discovery_sources(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        enabled_only: bool | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[DiscoverySourceRecord]:
        rows = sorted(self._discovery_sources.values(), key=lambda s: s.id)
        if forge is not None:
            valid_forge = validate_discovery_forge(forge)
            rows = [s for s in rows if s.forge == valid_forge]
        if enabled_only is not None:
            rows = [s for s in rows if s.enabled is enabled_only]
        return rows[offset : offset + limit]

    async def count_discovery_sources(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        enabled_only: bool | None = None,
    ) -> int:
        valid_forge = validate_discovery_forge(forge) if forge is not None else None
        return sum(
            1
            for s in self._discovery_sources.values()
            if (valid_forge is None or s.forge == valid_forge) and (enabled_only is None or s.enabled is enabled_only)
        )

    async def update_discovery_source(
        self,
        source_id: int,
        *,
        api_base_url: str | None = None,
        clear_api_base_url: bool = False,
        token_env: str | None = None,
        clear_token_env: bool = False,
        credential_profile_id: int | None = None,
        clear_credential_profile_id: bool = False,
        webhook_token_env: str | None = None,
        clear_webhook_token_env: bool = False,
        webhook_secret_env: str | None = None,
        clear_webhook_secret_env: bool = False,
        require_eidos_dir: bool | None = None,
        topic_filter: Sequence[str] | None = None,
        include_regex: str | None = None,
        clear_include_regex: bool = False,
        exclude_regex: str | None = None,
        clear_exclude_regex: bool = False,
        default_index_enabled: bool | None = None,
        auto_provision_webhook: bool | None = None,
        sync_interval_seconds: int | None = None,
        enabled: bool | None = None,
    ) -> DiscoverySourceRecord:
        existing = self._discovery_sources.get(source_id)
        if existing is None:
            raise KeyError(f"Discovery source {source_id} not found.")
        validate_discovery_bounds(sync_interval_seconds=sync_interval_seconds)
        topics = validate_topic_filter(list(topic_filter)) if topic_filter is not None else existing.topic_filter
        clean_inc = (
            None
            if clear_include_regex
            else (
                validate_safe_regex(include_regex, label="include_regex")
                if include_regex is not None
                else existing.include_regex
            )
        )
        clean_exc = (
            None
            if clear_exclude_regex
            else (
                validate_safe_regex(exclude_regex, label="exclude_regex")
                if exclude_regex is not None
                else existing.exclude_regex
            )
        )
        next_token_env = None if clear_token_env else (token_env if token_env is not None else existing.token_env)
        next_profile_id = (
            None
            if clear_credential_profile_id
            else (credential_profile_id if credential_profile_id is not None else existing.credential_profile_id)
        )
        self._check_profile_exclusivity(credential_profile_id=next_profile_id, token_env=next_token_env)
        if not clear_credential_profile_id and credential_profile_id is not None:
            self._validate_profile(
                credential_profile_id=credential_profile_id,
                forge=existing.forge,
                label="discovery source",
            )
        now = self._now()
        new_enabled = existing.enabled if enabled is None else enabled
        new_interval = existing.sync_interval_seconds if sync_interval_seconds is None else sync_interval_seconds
        next_sync_at = existing.next_sync_at
        if new_enabled and new_interval > 0 and next_sync_at is None:
            next_sync_at = now
        updated = replace(
            existing,
            api_base_url=None
            if clear_api_base_url
            else (api_base_url if api_base_url is not None else existing.api_base_url),
            token_env=next_token_env,
            credential_profile_id=next_profile_id,
            webhook_token_env=(
                None
                if clear_webhook_token_env
                else (webhook_token_env if webhook_token_env is not None else existing.webhook_token_env)
            ),
            webhook_secret_env=(
                None
                if clear_webhook_secret_env
                else (webhook_secret_env if webhook_secret_env is not None else existing.webhook_secret_env)
            ),
            require_eidos_dir=existing.require_eidos_dir if require_eidos_dir is None else require_eidos_dir,
            topic_filter=topics,
            include_regex=clean_inc,
            exclude_regex=clean_exc,
            default_index_enabled=(
                existing.default_index_enabled if default_index_enabled is None else default_index_enabled
            ),
            auto_provision_webhook=(
                existing.auto_provision_webhook if auto_provision_webhook is None else auto_provision_webhook
            ),
            sync_interval_seconds=new_interval,
            enabled=new_enabled,
            next_sync_at=next_sync_at,
            updated_at=now,
        )
        self._discovery_sources[source_id] = updated
        return updated

    async def delete_discovery_source(self, source_id: int) -> bool:
        existing = self._discovery_sources.pop(source_id, None)
        if existing is None:
            return False
        self._discovery_by_key.pop((existing.forge, existing.org_or_group), None)
        for rid, repo in list(self._repos.items()):
            if repo.discovery_source_id == source_id:
                self._repos[rid] = replace(repo, discovery_source_id=None)
        return True

    async def request_discovery_source_sync(self, source_id: int) -> DiscoverySourceRecord:
        existing = self._discovery_sources.get(source_id)
        if existing is None:
            raise KeyError(f"Discovery source {source_id} not found.")
        now = self._now()
        updated = replace(existing, sync_requested_at=now, next_sync_at=now, updated_at=now)
        self._discovery_sources[source_id] = updated
        return updated


__all__ = ["InMemoryApiIndexRepository"]
