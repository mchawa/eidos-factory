"""PostgreSQL 18 ApiIndexRepository using service-owned api_index.db.models and Core refs for worker-indexer tables."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import case, delete, desc, func, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError, ProgrammingError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col

from api_index.db.models import (
    API_INDEX_METADATA,
    ApiToken,
    ApiTokenRepo,
    AuditEvent,
    DiscoverySource,
    ForgeCredential,
    Repo,
    ServerSettings,
    index_jobs_table,
    repo_poll_state_table,
    snapshots_table,
)
from factory_core.db.engine import (
    audit_to_record,
    create_session_factory,
    discovery_source_to_record,
    enqueue_index_job_in_session,
    forge_credential_to_record,
    job_to_record,
    poll_state_to_record,
    repo_to_record,
    settings_to_record,
    snapshot_to_record,
    token_to_record,
)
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
    RepoPollStateRecord,
    RepoRecord,
    RepoUpsertInput,
    ServerSettingsRecord,
    SnapshotRecord,
    TokenRole,
    TokenScopeMode,
    TriggerSource,
    _escape_ilike,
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
)
from factory_core.security import validate_forge_credential_profile, validate_tracked_branches


def _is_undefined_table_error(exc: ProgrammingError) -> bool:
    """Return True only when PostgreSQL reports undefined_table (SQLSTATE 42P01)."""
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate is not None:
        return sqlstate == "42P01"
    msg = str(orig or exc).lower()
    return "undefined_table" in msg or ("relation " in msg and "does not exist" in msg)


def _integrity_sqlstate(exc: IntegrityError) -> str | None:
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return str(sqlstate) if sqlstate is not None else None


def _integrity_constraint_name(exc: IntegrityError) -> str | None:
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    return str(name) if isinstance(name, str) and name.strip() else None


def _is_check_violation(exc: IntegrityError) -> bool:
    """Return True when PostgreSQL reports check_violation (SQLSTATE 23514)."""
    sqlstate = _integrity_sqlstate(exc)
    if sqlstate is not None:
        return sqlstate == "23514"
    msg = str(getattr(exc, "orig", None) or exc).lower()
    return "check constraint" in msg or "checkviolation" in msg


def _is_unique_violation(exc: IntegrityError) -> bool:
    """Return True when PostgreSQL reports unique_violation (SQLSTATE 23505)."""
    sqlstate = _integrity_sqlstate(exc)
    if sqlstate is not None:
        return sqlstate == "23505"
    msg = str(getattr(exc, "orig", None) or exc).lower()
    return "unique" in msg or "duplicate" in msg


def _is_foreign_key_violation(exc: IntegrityError) -> bool:
    """Return True when PostgreSQL reports foreign_key_violation (SQLSTATE 23503)."""
    sqlstate = _integrity_sqlstate(exc)
    if sqlstate is not None:
        return sqlstate == "23503"
    msg = str(getattr(exc, "orig", None) or exc).lower()
    return "foreign key" in msg or "foreignkeyviolation" in msg


def _row_to_repo_record_with_poll(row: Any) -> RepoRecord:
    """Build RepoRecord from a Repo ORM object or a (Repo, last_polled_at, ...) joined tuple."""
    if isinstance(row, Repo):
        return repo_to_record(row)
    repo_model = row[0]
    poll_repo_id = row[1]
    poll_state: RepoPollStateRecord | None = None
    if poll_repo_id is not None:
        poll_state = poll_state_to_record(
            {
                "repo_id": poll_repo_id,
                "last_polled_at": row[2],
                "last_remote_sha": row[3],
                "poll_failure_count": row[4],
                "next_poll_at": row[5],
                "updated_at": row[6],
            }
        )
    return repo_to_record(repo_model, poll_state=poll_state)


_REQUIRED_CORE_TABLES: tuple[str, ...] = tuple(sorted(API_INDEX_METADATA.tables.keys()))
_CHECK_CORE_TABLES_SQL = text(
    "SELECT " + " AND ".join(f"to_regclass('{tbl}') IS NOT NULL" for tbl in _REQUIRED_CORE_TABLES)
)


class PostgresApiIndexRepository:
    """PostgreSQL 18 repository owning strictly api-index persistence queries."""

    def __init__(
        self,
        engine: AsyncEngine | None = None,
        *,
        session_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> None:
        if engine is None and session_factory is None:
            raise ValueError("Provide either engine or session_factory.")
        self._engine = engine
        self._session_factory = session_factory or (create_session_factory(engine) if engine is not None else None)
        self._tx_session: ContextVar[Any | None] = ContextVar(f"api_index_tx_session_{id(self)}", default=None)

    def _open_session(self) -> AbstractAsyncContextManager[Any]:
        assert self._session_factory is not None
        return self._session_factory()

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        """Execute multiple repository mutations atomically inside a single PostgreSQL transaction."""
        active = self._tx_session.get()
        if active is not None:
            async with active.begin_nested():
                yield
            return
        async with self._open_session() as session, session.begin():
            token = self._tx_session.set(session)
            try:
                yield
            finally:
                self._tx_session.reset(token)

    @asynccontextmanager
    async def _session_scope(self, *, write: bool = False) -> AsyncGenerator[Any]:
        active = self._tx_session.get()
        if active is not None:
            if write:
                async with active.begin_nested():
                    yield active
            else:
                yield active
            return
        if write:
            async with self._open_session() as session, session.begin():
                yield session
        else:
            async with self._open_session() as session:
                yield session

    @asynccontextmanager
    async def _worker_table_guard(self, session: Any) -> AsyncGenerator[None]:
        """Use a savepoint inside an active transaction so 42P01 does not abort the outer tx."""
        if self._tx_session.get() is not None:
            async with session.begin_nested():
                yield
        else:
            yield

    async def _recover_undefined_table(self, session: Any) -> None:
        if self._tx_session.get() is None:
            await session.rollback()

    async def check_health(self, *, timeout_seconds: float = 2.0) -> bool:
        async def _probe() -> bool:
            async with self._open_session() as session:
                res = await session.execute(_CHECK_CORE_TABLES_SQL)
                return bool(res.scalar())

        try:
            return await asyncio.wait_for(_probe(), timeout=max(0.05, float(timeout_seconds)))
        except (SQLAlchemyError, OSError, TimeoutError):
            return False

    # --- Server Settings ---

    async def get_server_settings(self) -> ServerSettingsRecord | None:
        async with self._session_scope(write=False) as session:
            row = (
                await session.execute(select(ServerSettings).where(col(ServerSettings.id) == 1))
            ).scalar_one_or_none()
            return settings_to_record(row) if row is not None else None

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
        now = _utc_now()
        set_cols: dict[str, Any] = {"updated_at": now}
        if enable_embeddings is not None:
            set_cols["enable_embeddings"] = enable_embeddings
        if default_history_depth is not None:
            set_cols["default_history_depth"] = default_history_depth
        if default_max_snapshots is not None:
            set_cols["default_max_snapshots"] = default_max_snapshots
        if default_poll_interval_seconds is not None:
            set_cols["default_poll_interval_seconds"] = default_poll_interval_seconds
        if clear_public_api_url:
            set_cols["public_api_url"] = None
        elif public_api_url is not None:
            set_cols["public_api_url"] = public_api_url
        if default_rate_limit_rpm is not None:
            set_cols["default_rate_limit_rpm"] = default_rate_limit_rpm
        if presigned_redirect_enabled is not None:
            set_cols["presigned_redirect_enabled"] = presigned_redirect_enabled
        if presigned_ttl_seconds is not None:
            set_cols["presigned_ttl_seconds"] = presigned_ttl_seconds
        if portal_enabled is not None:
            set_cols["portal_enabled"] = portal_enabled

        stmt = (
            pg_insert(ServerSettings)
            .values(
                id=1,
                enable_embeddings=True if enable_embeddings is None else enable_embeddings,
                default_history_depth=500 if default_history_depth is None else default_history_depth,
                default_max_snapshots=5 if default_max_snapshots is None else default_max_snapshots,
                default_poll_interval_seconds=(
                    300 if default_poll_interval_seconds is None else default_poll_interval_seconds
                ),
                public_api_url=None if clear_public_api_url else public_api_url,
                default_rate_limit_rpm=120 if default_rate_limit_rpm is None else default_rate_limit_rpm,
                presigned_redirect_enabled=(
                    False if presigned_redirect_enabled is None else presigned_redirect_enabled
                ),
                presigned_ttl_seconds=300 if presigned_ttl_seconds is None else presigned_ttl_seconds,
                portal_enabled=False if portal_enabled is None else portal_enabled,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=[col(ServerSettings.id)],
                set_=set_cols,
            )
            .returning(ServerSettings)
        )
        async with self._session_scope(write=True) as session:
            row = (await session.execute(stmt)).scalar_one()
            return settings_to_record(row)

    # --- Repositories ---

    @staticmethod
    def _repo_poll_select() -> Any:
        return select(
            Repo,
            repo_poll_state_table.c.repo_id,
            repo_poll_state_table.c.last_polled_at,
            repo_poll_state_table.c.last_remote_sha,
            repo_poll_state_table.c.poll_failure_count,
            repo_poll_state_table.c.next_poll_at,
            repo_poll_state_table.c.updated_at,
        ).outerjoin(repo_poll_state_table, repo_poll_state_table.c.repo_id == col(Repo.id))

    @staticmethod
    async def _validate_profile_in_session(
        session: Any,
        *,
        credential_profile_id: int | None,
        forge: str,
        label: str,
    ) -> None:
        if credential_profile_id is None:
            return
        prof = (
            await session.execute(select(ForgeCredential).where(col(ForgeCredential.id) == credential_profile_id))
        ).scalar_one_or_none()
        if prof is None:
            raise ValueError(f"Credential profile {credential_profile_id} not found.")
        if prof.forge != forge:
            raise ValueError(
                f"Credential profile {credential_profile_id} forge '{prof.forge}' does not match {label} forge '{forge}'."
            )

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
    ) -> RepoRecord:
        valid_forge = validate_forge(forge)
        norm_slug = normalize_repo_slug(slug)
        norm_default = default_branch.strip() or "main"
        norm_tracked = list(validate_tracked_branches(tracked_branches, default_branch=norm_default))
        validate_repo_bounds(
            history_depth=history_depth,
            max_snapshots=max_snapshots,
            poll_interval_seconds=poll_interval_seconds,
        )
        now = _utc_now()
        try:
            async with self._session_scope(write=True) as session:
                await self._validate_profile_in_session(
                    session,
                    credential_profile_id=credential_profile_id,
                    forge=valid_forge,
                    label="repository",
                )
                row = Repo(
                    forge=valid_forge,
                    slug=norm_slug,
                    default_branch=norm_default,
                    tracked_branches=norm_tracked,
                    clone_url=clone_url,
                    token_env=token_env,
                    webhook_secret_env=webhook_secret_env,
                    github_app_id=github_app_id,
                    github_app_installation_id=github_app_installation_id,
                    github_app_private_key_env=github_app_private_key_env,
                    github_app_private_key_file=github_app_private_key_file,
                    credential_profile_id=credential_profile_id,
                    enabled=enabled,
                    index_enabled=index_enabled,
                    portal_enabled=portal_enabled,
                    history_depth=history_depth,
                    max_snapshots=max_snapshots,
                    poll_interval_seconds=poll_interval_seconds,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                await session.flush()
                return repo_to_record(row)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise ValueError(f"Repository '{valid_forge}:{norm_slug}' already exists.") from exc
            if _is_foreign_key_violation(exc):
                raise ValueError(f"Credential profile {credential_profile_id} not found.") from exc
            if _is_check_violation(exc):
                cname = _integrity_constraint_name(exc)
                suffix = f" ({cname})" if cname else ""
                raise ValueError(
                    f"Invalid repository configuration for '{valid_forge}:{norm_slug}': "
                    f"database check constraint violated{suffix}."
                ) from exc
            raise

    async def upsert_repo(self, item: RepoUpsertInput) -> tuple[RepoRecord, bool]:
        results = await self.bulk_upsert_repos([item])
        return results[0]

    async def bulk_upsert_repos(self, items: Sequence[RepoUpsertInput]) -> list[tuple[RepoRecord, bool]]:
        deduped: dict[tuple[str, str], tuple[dict[str, Any], bool, bool]] = {}
        now = _utc_now()
        for item in items:
            valid_forge = validate_forge(item.forge)
            norm_slug = normalize_repo_slug(item.slug)
            norm_default = item.default_branch.strip() or "main"
            preserve_tracked = item.tracked_branches is None
            norm_tracked = list(
                validate_tracked_branches(
                    item.tracked_branches,
                    default_branch=norm_default,
                )
            )
            validate_repo_bounds(
                history_depth=item.history_depth,
                max_snapshots=item.max_snapshots,
                poll_interval_seconds=item.poll_interval_seconds,
            )
            deduped[(valid_forge, norm_slug)] = (
                {
                    "forge": valid_forge,
                    "slug": norm_slug,
                    "default_branch": norm_default,
                    "tracked_branches": norm_tracked,
                    "clone_url": item.clone_url,
                    "token_env": item.token_env,
                    "webhook_secret_env": item.webhook_secret_env,
                    "github_app_id": item.github_app_id,
                    "github_app_installation_id": item.github_app_installation_id,
                    "github_app_private_key_env": item.github_app_private_key_env,
                    "github_app_private_key_file": item.github_app_private_key_file,
                    "credential_profile_id": item.credential_profile_id,
                    "enabled": item.enabled,
                    "index_enabled": item.index_enabled,
                    "portal_enabled": item.portal_enabled,
                    "history_depth": item.history_depth,
                    "max_snapshots": item.max_snapshots,
                    "poll_interval_seconds": item.poll_interval_seconds,
                    "created_at": now,
                    "updated_at": now,
                },
                preserve_tracked,
                bool(item.update_auth),
            )
        if not deduped:
            return []

        ordered_keys = list(deduped.keys())
        sorted_keys = sorted(ordered_keys, key=lambda pair: (pair[1], pair[0]))
        by_key: dict[tuple[str, str], tuple[RepoRecord, bool]] = {}
        try:
            async with self._session_scope(write=True) as session:
                profile_ids = sorted(
                    {
                        int(payload["credential_profile_id"])
                        for payload, _, _ in deduped.values()
                        if payload["credential_profile_id"] is not None
                    }
                )
                profile_forge_by_id: dict[int, str] = {}
                if profile_ids:
                    prof_rows = (
                        await session.execute(
                            select(col(ForgeCredential.id), col(ForgeCredential.forge)).where(
                                col(ForgeCredential.id).in_(profile_ids)
                            )
                        )
                    ).all()
                    profile_forge_by_id = {int(pid): str(pforge) for pid, pforge in prof_rows}
                    missing = [pid for pid in profile_ids if pid not in profile_forge_by_id]
                    if missing:
                        raise ValueError(f"Credential profile {missing[0]} not found.")
                for key in sorted_keys:
                    payload, preserve_tracked, update_auth = deduped[key]
                    pid = payload["credential_profile_id"]
                    if pid is not None and profile_forge_by_id[int(pid)] != payload["forge"]:
                        raise ValueError(
                            f"Credential profile {pid} forge '{profile_forge_by_id[int(pid)]}' "
                            f"does not match repository forge '{payload['forge']}'."
                        )
                    stmt = pg_insert(Repo).values(**payload)
                    tracked_update_expr: Any = (
                        case(
                            (
                                or_(
                                    col(Repo.tracked_branches) == text("'[]'::jsonb"),
                                    col(Repo.tracked_branches) == func.jsonb_build_array(col(Repo.default_branch)),
                                ),
                                stmt.excluded.tracked_branches,
                            ),
                            else_=col(Repo.tracked_branches),
                        )
                        if preserve_tracked
                        else stmt.excluded.tracked_branches
                    )
                    update_cols: dict[str, Any] = {
                        "default_branch": stmt.excluded.default_branch,
                        "tracked_branches": tracked_update_expr,
                        "clone_url": stmt.excluded.clone_url,
                        "webhook_secret_env": stmt.excluded.webhook_secret_env,
                        "enabled": stmt.excluded.enabled,
                        "index_enabled": stmt.excluded.index_enabled,
                        "portal_enabled": stmt.excluded.portal_enabled,
                        "history_depth": stmt.excluded.history_depth,
                        "max_snapshots": stmt.excluded.max_snapshots,
                        "poll_interval_seconds": stmt.excluded.poll_interval_seconds,
                        "updated_at": stmt.excluded.updated_at,
                    }
                    if update_auth:
                        update_cols.update(
                            {
                                "token_env": stmt.excluded.token_env,
                                "github_app_id": stmt.excluded.github_app_id,
                                "github_app_installation_id": stmt.excluded.github_app_installation_id,
                                "github_app_private_key_env": stmt.excluded.github_app_private_key_env,
                                "github_app_private_key_file": stmt.excluded.github_app_private_key_file,
                                "credential_profile_id": stmt.excluded.credential_profile_id,
                            }
                        )
                    stmt = stmt.on_conflict_do_update(
                        constraint="repos_forge_slug_key",
                        set_=update_cols,
                    ).returning(Repo, text("(xmax = 0) AS created"))
                    row_tuple = (await session.execute(stmt)).one()
                    model, created = row_tuple[0], bool(row_tuple[1])
                    by_key[key] = (repo_to_record(model), created)
        except IntegrityError as exc:
            if _is_foreign_key_violation(exc):
                raise ValueError("Referenced credential profile does not exist.") from exc
            if _is_check_violation(exc):
                cname = _integrity_constraint_name(exc)
                suffix = f" ({cname})" if cname else ""
                raise ValueError(
                    f"Invalid repository configuration in bulk upsert: database check constraint violated{suffix}."
                ) from exc
            if _is_unique_violation(exc):
                raise ValueError("Repository already exists.") from exc
            raise
        return [by_key[k] for k in ordered_keys]

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    row = (await session.execute(self._repo_poll_select().where(col(Repo.id) == repo_id))).one_or_none()
                return _row_to_repo_record_with_poll(row) if row is not None else None
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                fallback = (await session.execute(select(Repo).where(col(Repo.id) == repo_id))).scalar_one_or_none()
                return repo_to_record(fallback) if fallback is not None else None

    async def get_repo_by_forge_slug(self, forge: ForgeKind, slug: str) -> RepoRecord | None:
        valid_forge = validate_forge(forge)
        norm_slug = normalize_repo_slug(slug)
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    row = (
                        await session.execute(
                            self._repo_poll_select().where(col(Repo.forge) == valid_forge, col(Repo.slug) == norm_slug)
                        )
                    ).one_or_none()
                return _row_to_repo_record_with_poll(row) if row is not None else None
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                fallback = (
                    await session.execute(
                        select(Repo).where(col(Repo.forge) == valid_forge, col(Repo.slug) == norm_slug)
                    )
                ).scalar_one_or_none()
                return repo_to_record(fallback) if fallback is not None else None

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
        if repo_ids is not None and len(repo_ids) == 0:
            return []
        valid_forge = validate_forge(forge) if forge is not None else None
        effective_enabled = enabled if enabled is not None else (True if enabled_only else None)

        def _apply_filters(stmt: Any) -> Any:
            if effective_enabled is not None:
                stmt = stmt.where(col(Repo.enabled).is_(effective_enabled))
            if valid_forge is not None:
                stmt = stmt.where(col(Repo.forge) == valid_forge)
            if repo_ids is not None:
                stmt = stmt.where(col(Repo.id).in_(list(repo_ids)))
            if search and search.strip():
                escaped = _escape_ilike(search.strip())
                stmt = stmt.where(col(Repo.slug).ilike(f"%{escaped}%", escape="\\"))
            return stmt.order_by(col(Repo.id).asc()).offset(offset).limit(limit)

        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    rows = (await session.execute(_apply_filters(self._repo_poll_select()))).all()
                return [_row_to_repo_record_with_poll(r) for r in rows]
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                fallback_rows = (await session.execute(_apply_filters(select(Repo)))).scalars().all()
                return [repo_to_record(r) for r in fallback_rows]

    async def count_repos(
        self,
        *,
        enabled_only: bool = False,
        enabled: bool | None = None,
        forge: ForgeKind | None = None,
        repo_ids: Sequence[int] | None = None,
        search: str | None = None,
    ) -> int:
        if repo_ids is not None and len(repo_ids) == 0:
            return 0
        valid_forge = validate_forge(forge) if forge is not None else None
        effective_enabled = enabled if enabled is not None else (True if enabled_only else None)
        stmt = select(func.count(col(Repo.id)))
        if effective_enabled is not None:
            stmt = stmt.where(col(Repo.enabled).is_(effective_enabled))
        if valid_forge is not None:
            stmt = stmt.where(col(Repo.forge) == valid_forge)
        if repo_ids is not None:
            stmt = stmt.where(col(Repo.id).in_(list(repo_ids)))
        if search and search.strip():
            escaped = _escape_ilike(search.strip())
            stmt = stmt.where(col(Repo.slug).ilike(f"%{escaped}%", escape="\\"))
        async with self._session_scope(write=False) as session:
            return int((await session.execute(stmt)).scalar_one() or 0)

    async def get_repo_slugs_by_ids(self, repo_ids: Sequence[int]) -> dict[int, str]:
        unique_ids = sorted({int(rid) for rid in repo_ids})
        if not unique_ids:
            return {}
        stmt = select(col(Repo.id), col(Repo.slug)).where(col(Repo.id).in_(unique_ids))
        async with self._session_scope(write=False) as session:
            rows = (await session.execute(stmt)).all()
            return {int(rid): str(slug) for rid, slug in rows if rid is not None}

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
        validate_repo_bounds(
            history_depth=None if clear_history_depth else history_depth,
            max_snapshots=None if clear_max_snapshots else max_snapshots,
            poll_interval_seconds=None if clear_poll_interval_seconds else poll_interval_seconds,
        )
        try:
            async with self._session_scope(write=True) as session:
                row = (
                    await session.execute(select(Repo).where(col(Repo.id) == repo_id).with_for_update())
                ).scalar_one_or_none()
                if row is None:
                    raise KeyError(f"Repository {repo_id} not found.")
                if not clear_credential_profile_id and credential_profile_id is not None:
                    await self._validate_profile_in_session(
                        session,
                        credential_profile_id=credential_profile_id,
                        forge=row.forge,
                        label="repository",
                    )
                old_default = row.default_branch
                if default_branch is not None:
                    row.default_branch = default_branch.strip() or "main"
                if clear_tracked_branches:
                    row.tracked_branches = [row.default_branch]
                elif tracked_branches is not None:
                    row.tracked_branches = list(
                        validate_tracked_branches(tracked_branches, default_branch=row.default_branch)
                    )
                elif default_branch is not None and (
                    not row.tracked_branches or list(row.tracked_branches) == [old_default]
                ):
                    row.tracked_branches = [row.default_branch]
                if clear_clone_url:
                    row.clone_url = None
                elif clone_url is not None:
                    row.clone_url = clone_url
                if clear_token_env:
                    row.token_env = None
                elif token_env is not None:
                    row.token_env = token_env
                if clear_webhook_secret_env:
                    row.webhook_secret_env = None
                elif webhook_secret_env is not None:
                    row.webhook_secret_env = webhook_secret_env
                if clear_github_app_id:
                    row.github_app_id = None
                elif github_app_id is not None:
                    row.github_app_id = github_app_id
                if clear_github_app_installation_id:
                    row.github_app_installation_id = None
                elif github_app_installation_id is not None:
                    row.github_app_installation_id = github_app_installation_id
                if clear_github_app_private_key_env:
                    row.github_app_private_key_env = None
                elif github_app_private_key_env is not None:
                    row.github_app_private_key_env = github_app_private_key_env
                if clear_github_app_private_key_file:
                    row.github_app_private_key_file = None
                elif github_app_private_key_file is not None:
                    row.github_app_private_key_file = github_app_private_key_file
                if clear_credential_profile_id:
                    row.credential_profile_id = None
                elif credential_profile_id is not None:
                    row.credential_profile_id = credential_profile_id
                if enabled is not None:
                    row.enabled = enabled
                if index_enabled is not None:
                    row.index_enabled = index_enabled
                if clear_portal_enabled:
                    row.portal_enabled = None
                elif portal_enabled is not None:
                    row.portal_enabled = portal_enabled
                if clear_history_depth:
                    row.history_depth = None
                elif history_depth is not None:
                    row.history_depth = history_depth
                if clear_max_snapshots:
                    row.max_snapshots = None
                elif max_snapshots is not None:
                    row.max_snapshots = max_snapshots
                if clear_poll_interval_seconds:
                    row.poll_interval_seconds = None
                elif poll_interval_seconds is not None:
                    row.poll_interval_seconds = poll_interval_seconds
                row.updated_at = _utc_now()
                await session.flush()
                return repo_to_record(row)
        except IntegrityError as exc:
            if _is_foreign_key_violation(exc):
                raise ValueError(f"Credential profile {credential_profile_id} not found.") from exc
            if _is_check_violation(exc):
                cname = _integrity_constraint_name(exc)
                suffix = f" ({cname})" if cname else ""
                raise ValueError(
                    f"Invalid repository configuration for repository {repo_id}: "
                    f"database check constraint violated{suffix}."
                ) from exc
            if _is_unique_violation(exc):
                raise ValueError(
                    f"Repository {repo_id} conflicts with an existing repository (already exists)."
                ) from exc
            raise

    async def delete_repo(self, repo_id: int) -> bool:
        """Delete a repo and clean worker-indexer rows (index_jobs, snapshots, repo_poll_state) in the same tx."""
        async with self._session_scope(write=True) as session:
            # Serialize repo deletion against every repo-scoped writer (enqueue_job, commit_snapshot, poll_state).
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": repo_id})
            res = cast(CursorResult[Any], await session.execute(delete(Repo).where(col(Repo.id) == repo_id)))
            deleted = (res.rowcount or 0) > 0
            if not deleted:
                return False
            # Clean logical-FK worker-indexer rows inside savepoints so isolated api-index-only DBs never abort.
            for worker_table in (index_jobs_table, snapshots_table, repo_poll_state_table):
                try:
                    async with session.begin_nested():
                        await session.execute(delete(worker_table).where(worker_table.c.repo_id == repo_id))
                except ProgrammingError as exc:
                    if not _is_undefined_table_error(exc):
                        raise
                    continue
            return True

    # --- Snapshots (Read-Only Core Queries) ---

    async def get_snapshot(self, snapshot_id: int) -> SnapshotRecord | None:
        stmt = select(snapshots_table).where(snapshots_table.c.id == snapshot_id)
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    row = (await session.execute(stmt)).mappings().one_or_none()
                return snapshot_to_record(row) if row is not None else None
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return None

    async def get_latest_snapshot(
        self,
        repo_id: int,
        *,
        branch: str | None = None,
        schema_version: str | None = None,
    ) -> SnapshotRecord | None:
        clean_branch = branch.strip() if isinstance(branch, str) else ""
        if clean_branch:
            stmt = select(snapshots_table).where(
                snapshots_table.c.repo_id == repo_id,
                snapshots_table.c.branch == clean_branch,
            )
        else:
            stmt = (
                select(snapshots_table)
                .join(Repo, col(Repo.id) == snapshots_table.c.repo_id)
                .where(
                    snapshots_table.c.repo_id == repo_id,
                    snapshots_table.c.branch == col(Repo.default_branch),
                )
            )
        if schema_version is None:
            stmt = stmt.where(snapshots_table.c.is_latest.is_(True))
        else:
            stmt = (
                stmt.where(snapshots_table.c.schema_version == schema_version)
                .order_by(
                    desc(snapshots_table.c.is_latest),
                    desc(snapshots_table.c.built_at),
                    desc(snapshots_table.c.id),
                )
                .limit(1)
            )
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    row = (await session.execute(stmt)).mappings().one_or_none()
                return snapshot_to_record(row) if row is not None else None
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return None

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
        clean_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        stmt = select(snapshots_table).where(
            snapshots_table.c.repo_id == repo_id,
            func.lower(snapshots_table.c.commit_sha) == clean_sha,
        )
        if clean_branch is not None:
            stmt = stmt.where(snapshots_table.c.branch == clean_branch)
        if schema_version is not None:
            stmt = stmt.where(snapshots_table.c.schema_version == schema_version)
        if embedding_schema_version is not None:
            stmt = stmt.where(snapshots_table.c.embedding_schema_version == embedding_schema_version)
        if clean_branch is None:
            stmt = stmt.outerjoin(Repo, col(Repo.id) == snapshots_table.c.repo_id).order_by(
                case((snapshots_table.c.branch == col(Repo.default_branch), 1), else_=0).desc(),
                desc(snapshots_table.c.is_latest),
                desc(snapshots_table.c.built_at),
                desc(snapshots_table.c.id),
            )
        else:
            stmt = stmt.order_by(
                desc(snapshots_table.c.is_latest),
                desc(snapshots_table.c.built_at),
                desc(snapshots_table.c.id),
            )
        stmt = stmt.limit(1)
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    row = (await session.execute(stmt)).mappings().one_or_none()
                return snapshot_to_record(row) if row is not None else None
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return None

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
        stmt = select(snapshots_table).where(snapshots_table.c.repo_id == repo_id)
        if clean_branch is not None:
            stmt = stmt.where(snapshots_table.c.branch == clean_branch)
        trimmed_portal_prefix = func.btrim(snapshots_table.c.portal_prefix, literal(" \t\n\r\f\v"))
        if has_portal is True:
            stmt = stmt.where(
                snapshots_table.c.portal_prefix.is_not(None),
                trimmed_portal_prefix != "",
            )
        elif has_portal is False:
            stmt = stmt.where(
                or_(
                    snapshots_table.c.portal_prefix.is_(None),
                    trimmed_portal_prefix == "",
                )
            )
        stmt = stmt.order_by(desc(snapshots_table.c.built_at), desc(snapshots_table.c.id)).limit(clamped_limit)
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    rows = (await session.execute(stmt)).mappings().all()
                return [snapshot_to_record(s) for s in rows]
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return []

    async def count_indexed_repos(self) -> int:
        stmt = select(func.count(func.distinct(snapshots_table.c.repo_id))).where(snapshots_table.c.is_latest.is_(True))
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    return int((await session.execute(stmt)).scalar_one() or 0)
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return 0

    async def get_latest_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, SnapshotRecord]:
        unique_ids = sorted(set(int(rid) for rid in repo_ids))
        if not unique_ids:
            return {}
        stmt = (
            select(snapshots_table)
            .join(Repo, col(Repo.id) == snapshots_table.c.repo_id)
            .where(
                snapshots_table.c.is_latest.is_(True),
                snapshots_table.c.repo_id.in_(unique_ids),
                snapshots_table.c.branch == col(Repo.default_branch),
            )
        )
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    rows = (await session.execute(stmt)).mappings().all()
                return {int(row["repo_id"]): snapshot_to_record(row) for row in rows}
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return {}

    async def get_branch_latest_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, list[SnapshotRecord]]:
        unique_ids = sorted(set(int(rid) for rid in repo_ids))
        if not unique_ids:
            return {}
        stmt = (
            select(snapshots_table)
            .where(
                snapshots_table.c.is_latest.is_(True),
                snapshots_table.c.repo_id.in_(unique_ids),
            )
            .order_by(snapshots_table.c.repo_id.asc(), snapshots_table.c.branch.asc())
        )
        grouped: dict[int, list[SnapshotRecord]] = {rid: [] for rid in unique_ids}
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    rows = (await session.execute(stmt)).mappings().all()
                for row in rows:
                    grouped.setdefault(int(row["repo_id"]), []).append(snapshot_to_record(row))
                return grouped
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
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
        clamped_default = max(1, min(100, int(default_limit)))
        limits = {
            rid: (
                max(1, min(100, int(max_per_repo[rid])))
                if max_per_repo is not None and rid in max_per_repo
                else clamped_default
            )
            for rid in unique_ids
        }
        excluded_ids = sorted(set(int(sid) for sid in exclude_snapshot_ids)) if exclude_snapshot_ids else []
        clean_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        is_default_branch = case((snapshots_table.c.branch == col(Repo.default_branch), 1), else_=0).desc()
        row_num = (
            func.row_number()
            .over(
                partition_by=snapshots_table.c.repo_id,
                order_by=(
                    desc(snapshots_table.c.is_latest),
                    is_default_branch,
                    desc(snapshots_table.c.built_at),
                    desc(snapshots_table.c.id),
                ),
            )
            .label("_rn")
        )
        inner = (
            select(*snapshots_table.c, row_num)
            .outerjoin(Repo, col(Repo.id) == snapshots_table.c.repo_id)
            .where(snapshots_table.c.repo_id.in_(unique_ids))
        )
        if excluded_ids:
            inner = inner.where(snapshots_table.c.id.notin_(excluded_ids))
        if clean_branch is not None:
            inner = inner.where(snapshots_table.c.branch == clean_branch)
        if schema_version is not None:
            inner = inner.where(snapshots_table.c.schema_version == schema_version)
        ranked = inner.subquery("ranked_snapshots")

        repos_by_limit: dict[int, list[int]] = {}
        for rid, lim in sorted(limits.items()):
            repos_by_limit.setdefault(lim, []).append(rid)

        if len(repos_by_limit) == 1:
            limit_expr: Any = next(iter(repos_by_limit))
        else:
            modal_limit = max(
                repos_by_limit.items(),
                key=lambda item: (len(item[1]), item[0] == clamped_default, -item[0]),
            )[0]
            whens = [
                (ranked.c.repo_id.in_(rids), lim) for lim, rids in sorted(repos_by_limit.items()) if lim != modal_limit
            ]
            limit_expr = case(*whens, else_=modal_limit)
        stmt = (
            select(ranked)
            .where(ranked.c._rn <= limit_expr)
            .order_by(ranked.c.repo_id.asc(), desc(ranked.c.built_at), desc(ranked.c.id))
        )
        grouped: dict[int, list[SnapshotRecord]] = {rid: [] for rid in unique_ids}
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    rows = (await session.execute(stmt)).mappings().all()
                for row in rows:
                    rec = snapshot_to_record(row)
                    grouped[rec.repo_id].append(rec)
                return grouped
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return grouped

    async def count_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, int]:
        unique_ids = sorted(set(int(rid) for rid in repo_ids))
        if not unique_ids:
            return {}
        stmt = (
            select(snapshots_table.c.repo_id, func.count(snapshots_table.c.id))
            .where(snapshots_table.c.repo_id.in_(unique_ids))
            .group_by(snapshots_table.c.repo_id)
        )
        counts = {rid: 0 for rid in unique_ids}
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    rows = (await session.execute(stmt)).all()
                for rid, cnt in rows:
                    counts[int(rid)] = int(cnt)
                return counts
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return counts

    # --- Index Jobs (Core Queries + Shared Pure-SQL Coalescing Enqueue) ---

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
        async with self._session_scope(write=True) as session:
            return await enqueue_index_job_in_session(
                session,
                repo_id=repo_id,
                requested_sha=requested_sha,
                branch=branch,
                trigger_source=trigger_source,
                priority=priority,
                max_attempts=max_attempts,
                run_after=run_after,
            )

    async def get_job(self, job_id: int) -> IndexJobRecord | None:
        stmt = select(index_jobs_table).where(index_jobs_table.c.id == job_id)
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    row = (await session.execute(stmt)).mappings().one_or_none()
                return job_to_record(row) if row is not None else None
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return None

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
        stmt = select(index_jobs_table)
        if repo_id is not None:
            stmt = stmt.where(index_jobs_table.c.repo_id == repo_id)
        if status is not None:
            stmt = stmt.where(index_jobs_table.c.status == status)
        stmt = (
            stmt.order_by(desc(index_jobs_table.c.created_at), desc(index_jobs_table.c.id)).offset(offset).limit(limit)
        )
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    rows = (await session.execute(stmt)).mappings().all()
                return [job_to_record(j) for j in rows]
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return []

    async def count_jobs(
        self,
        *,
        repo_id: int | None = None,
        status: JobStatus | None = None,
    ) -> int:
        if status is not None:
            validate_job_status(status)
        stmt = select(func.count(index_jobs_table.c.id))
        if repo_id is not None:
            stmt = stmt.where(index_jobs_table.c.repo_id == repo_id)
        if status is not None:
            stmt = stmt.where(index_jobs_table.c.status == status)
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    return int((await session.execute(stmt)).scalar_one() or 0)
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return 0

    async def get_active_jobs_for_repos(self, repo_ids: Sequence[int]) -> dict[int, list[IndexJobRecord]]:
        unique_ids = sorted(set(int(rid) for rid in repo_ids))
        if not unique_ids:
            return {}
        stmt = (
            select(index_jobs_table)
            .where(
                index_jobs_table.c.repo_id.in_(unique_ids),
                index_jobs_table.c.status.in_(("running", "queued")),
            )
            .order_by(
                index_jobs_table.c.repo_id.asc(),
                case((index_jobs_table.c.status == "running", 0), else_=1).asc(),
                index_jobs_table.c.priority.asc(),
                index_jobs_table.c.id.asc(),
            )
        )
        grouped: dict[int, list[IndexJobRecord]] = {rid: [] for rid in unique_ids}
        async with self._session_scope(write=False) as session:
            try:
                async with self._worker_table_guard(session):
                    rows = (await session.execute(stmt)).mappings().all()
                for row in rows:
                    grouped.setdefault(int(row["repo_id"]), []).append(job_to_record(row))
                return grouped
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                return grouped

    async def retry_job(self, job_id: int) -> IndexJobRecord:
        job = await self.get_job(job_id)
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
        async with self._session_scope(write=True) as session:
            try:
                async with self._worker_table_guard(session):
                    job_repo_id = (
                        await session.execute(select(index_jobs_table.c.repo_id).where(index_jobs_table.c.id == job_id))
                    ).scalar_one_or_none()
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                raise KeyError(f"Index job {job_id} not found.") from None
            if job_repo_id is None:
                raise KeyError(f"Index job {job_id} not found.")
            await session.execute(text("SELECT pg_advisory_xact_lock(:repo_id)"), {"repo_id": int(job_repo_id)})

            locked_row = (
                (
                    await session.execute(
                        select(index_jobs_table).where(index_jobs_table.c.id == job_id).with_for_update()
                    )
                )
                .mappings()
                .one_or_none()
            )
            if locked_row is None:
                raise KeyError(f"Index job {job_id} not found.")
            status = str(locked_row["status"])
            if status not in ("queued", "running"):
                raise JobStateConflictError(f"Job {job_id} in state '{status}' cannot be cancelled.")
            now = _utc_now()
            updated_row = (
                (
                    await session.execute(
                        update(index_jobs_table)
                        .where(index_jobs_table.c.id == job_id)
                        .values(
                            status="cancelled",
                            finished_at=now,
                            lease_expires_at=None,
                            error_message=truncate_error_message(reason),
                            updated_at=now,
                        )
                        .returning(index_jobs_table)
                    )
                )
                .mappings()
                .one()
            )
            return job_to_record(updated_row)

    async def get_queue_stats(self) -> QueueStats:
        now = _utc_now()
        async with self._session_scope(write=False) as session:
            repos_total = int((await session.execute(select(func.count(col(Repo.id))))).scalar_one() or 0)
            repos_enabled = int(
                (
                    await session.execute(select(func.count(col(Repo.id))).where(col(Repo.enabled).is_(True)))
                ).scalar_one()
                or 0
            )
            try:
                async with self._worker_table_guard(session):
                    snapshots_total = int(
                        (await session.execute(select(func.count(snapshots_table.c.id)))).scalar_one() or 0
                    )
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                snapshots_total = 0
            active_tokens = int(
                (
                    await session.execute(
                        select(func.count(col(ApiToken.id))).where(
                            col(ApiToken.revoked_at).is_(None),
                            or_(col(ApiToken.expires_at).is_(None), col(ApiToken.expires_at) > now),
                        )
                    )
                ).scalar_one()
                or 0
            )
            try:
                async with self._worker_table_guard(session):
                    job_rows = (
                        await session.execute(
                            select(index_jobs_table.c.status, func.count(index_jobs_table.c.id)).group_by(
                                index_jobs_table.c.status
                            )
                        )
                    ).all()
            except ProgrammingError as exc:
                if not _is_undefined_table_error(exc):
                    raise
                await self._recover_undefined_table(session)
                job_rows = []
            counts = {"queued": 0, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0}
            for st, cnt in job_rows:
                counts[str(st)] = int(cnt)
        return QueueStats(
            repos_total=repos_total,
            repos_enabled=repos_enabled,
            snapshots_total=snapshots_total,
            active_tokens=active_tokens,
            jobs_queued=counts["queued"],
            jobs_running=counts["running"],
            jobs_succeeded=counts["succeeded"],
            jobs_failed=counts["failed"],
            jobs_cancelled=counts["cancelled"],
        )

    # --- API Tokens ---

    async def _load_token_repo_ids(self, session: Any, token_ids: Sequence[int]) -> dict[int, tuple[int, ...]]:
        if not token_ids:
            return {}
        rows = (
            await session.execute(
                select(col(ApiTokenRepo.token_id), col(ApiTokenRepo.repo_id)).where(
                    col(ApiTokenRepo.token_id).in_(list(token_ids))
                )
            )
        ).all()
        grouped: dict[int, list[int]] = {}
        for tok_id, rep_id in rows:
            grouped.setdefault(int(tok_id), []).append(int(rep_id))
        return {k: tuple(sorted(set(v))) for k, v in grouped.items()}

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
        unique_repo_ids = tuple(sorted(set(repo_ids))) if valid_scope == "selected_repos" else ()
        now = _utc_now()
        try:
            async with self._session_scope(write=True) as session:
                if unique_repo_ids:
                    found_ids = set(
                        (await session.execute(select(col(Repo.id)).where(col(Repo.id).in_(list(unique_repo_ids)))))
                        .scalars()
                        .all()
                    )
                    missing = [rid for rid in unique_repo_ids if rid not in found_ids]
                    if missing:
                        raise KeyError(f"Repository {missing[0]} not found.")
                row = ApiToken(
                    name=clean_name,
                    token_prefix=token_prefix,
                    token_hash=clean_hash,
                    role=valid_role,
                    scope_mode=valid_scope,
                    rate_limit_rpm=rate_limit_rpm,
                    expires_at=ensure_utc(expires_at),
                    revoked_at=None,
                    last_used_at=None,
                    created_by=created_by.strip() or "admin",
                    created_at=now,
                )
                session.add(row)
                await session.flush()
                assert row.id is not None
                for rid in unique_repo_ids:
                    session.add(ApiTokenRepo(token_id=row.id, repo_id=rid))
                await session.flush()
                return token_to_record(row, unique_repo_ids)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise ValueError("An API token with this hash already exists.") from exc
            if _is_foreign_key_violation(exc):
                raise KeyError("One or more referenced repositories were not found.") from exc
            if _is_check_violation(exc):
                cname = _integrity_constraint_name(exc)
                suffix = f" ({cname})" if cname else ""
                raise ValueError(
                    f"Invalid API token configuration: database check constraint violated{suffix}."
                ) from exc
            raise

    async def get_api_token(self, token_id: int) -> ApiTokenRecord | None:
        async with self._session_scope(write=False) as session:
            row = (await session.execute(select(ApiToken).where(col(ApiToken.id) == token_id))).scalar_one_or_none()
            if row is None:
                return None
            assert row.id is not None
            repo_map = await self._load_token_repo_ids(session, [row.id])
            return token_to_record(row, repo_map.get(row.id, ()))

    async def get_api_token_by_hash(self, token_hash: str) -> ApiTokenRecord | None:
        clean_hash = token_hash.strip().lower()
        async with self._session_scope(write=False) as session:
            row = (
                await session.execute(select(ApiToken).where(col(ApiToken.token_hash) == clean_hash))
            ).scalar_one_or_none()
            if row is None:
                return None
            assert row.id is not None
            repo_map = await self._load_token_repo_ids(session, [row.id])
            return token_to_record(row, repo_map.get(row.id, ()))

    async def list_api_tokens(
        self,
        *,
        include_revoked: bool = True,
        limit: int = 200,
        offset: int = 0,
    ) -> list[ApiTokenRecord]:
        stmt = select(ApiToken)
        if not include_revoked:
            stmt = stmt.where(col(ApiToken.revoked_at).is_(None))
        stmt = stmt.order_by(desc(col(ApiToken.created_at)), desc(col(ApiToken.id))).offset(offset).limit(limit)
        async with self._session_scope(write=False) as session:
            rows = (await session.execute(stmt)).scalars().all()
            ids = [r.id for r in rows if r.id is not None]
            repo_map = await self._load_token_repo_ids(session, ids)
            return [token_to_record(r, repo_map.get(r.id or 0, ())) for r in rows]

    async def count_api_tokens(
        self,
        *,
        include_revoked: bool = True,
    ) -> int:
        stmt = select(func.count(col(ApiToken.id)))
        if not include_revoked:
            stmt = stmt.where(col(ApiToken.revoked_at).is_(None))
        async with self._session_scope(write=False) as session:
            return int((await session.execute(stmt)).scalar_one() or 0)

    async def revoke_api_token(
        self,
        token_id: int,
        *,
        revoked_at: datetime | None = None,
    ) -> ApiTokenRecord | None:
        when = ensure_utc(revoked_at) or _utc_now()
        async with self._session_scope(write=True) as session:
            row = (
                await session.execute(select(ApiToken).where(col(ApiToken.id) == token_id).with_for_update())
            ).scalar_one_or_none()
            if row is None:
                return None
            if row.revoked_at is None:
                row.revoked_at = when
                await session.flush()
            assert row.id is not None
            repo_map = await self._load_token_repo_ids(session, [row.id])
            return token_to_record(row, repo_map.get(row.id, ()))

    async def touch_token_last_used(
        self,
        token_id: int,
        *,
        used_at: datetime | None = None,
    ) -> None:
        when = ensure_utc(used_at) or _utc_now()
        async with self._session_scope(write=True) as session:
            await session.execute(update(ApiToken).where(col(ApiToken.id) == token_id).values(last_used_at=when))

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
        now = _utc_now()
        async with self._session_scope(write=True) as session:
            row = AuditEvent(
                actor=actor.strip() or "system",
                action=action.strip(),
                target_type=target_type.strip(),
                target_id=str(target_id),
                details=dict(details) if details else {},
                created_at=now,
            )
            session.add(row)
            await session.flush()
            return audit_to_record(row)

    async def list_audit_events(
        self,
        *,
        actor: str | None = None,
        target_type: str | None = None,
        action: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AuditEventRecord]:
        stmt = select(AuditEvent)
        if actor and actor.strip():
            escaped = _escape_ilike(actor.strip())
            stmt = stmt.where(col(AuditEvent.actor).ilike(f"%{escaped}%", escape="\\"))
        if target_type is not None:
            stmt = stmt.where(col(AuditEvent.target_type) == target_type)
        if action is not None:
            stmt = stmt.where(col(AuditEvent.action) == action)
        stmt = stmt.order_by(desc(col(AuditEvent.created_at)), desc(col(AuditEvent.id))).offset(offset).limit(limit)
        async with self._session_scope(write=False) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [audit_to_record(ev) for ev in rows]

    async def count_audit_events(
        self,
        *,
        actor: str | None = None,
        target_type: str | None = None,
        action: str | None = None,
    ) -> int:
        stmt = select(func.count(col(AuditEvent.id)))
        if actor and actor.strip():
            escaped = _escape_ilike(actor.strip())
            stmt = stmt.where(col(AuditEvent.actor).ilike(f"%{escaped}%", escape="\\"))
        if target_type is not None:
            stmt = stmt.where(col(AuditEvent.target_type) == target_type)
        if action is not None:
            stmt = stmt.where(col(AuditEvent.action) == action)
        async with self._session_scope(write=False) as session:
            return int((await session.execute(stmt)).scalar_one() or 0)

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
        now = _utc_now()
        try:
            async with self._session_scope(write=True) as session:
                row = ForgeCredential(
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
                session.add(row)
                await session.flush()
                return forge_credential_to_record(row)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise ValueError(f"Credential profile '{clean_name}' already exists.") from exc
            if _is_check_violation(exc):
                cname = _integrity_constraint_name(exc)
                suffix = f" ({cname})" if cname else ""
                raise ValueError(
                    f"Invalid credential profile '{clean_name}': database check constraint violated{suffix}."
                ) from exc
            raise

    async def get_forge_credential(self, credential_id: int) -> ForgeCredentialRecord | None:
        async with self._session_scope(write=False) as session:
            row = (
                await session.execute(select(ForgeCredential).where(col(ForgeCredential.id) == credential_id))
            ).scalar_one_or_none()
            return forge_credential_to_record(row) if row is not None else None

    async def list_forge_credentials(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        auth_kind: CredentialAuthKind | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[ForgeCredentialRecord]:
        stmt = select(ForgeCredential)
        if forge is not None:
            stmt = stmt.where(col(ForgeCredential.forge) == validate_credential_forge(forge))
        if auth_kind is not None:
            stmt = stmt.where(col(ForgeCredential.auth_kind) == validate_credential_auth_kind(auth_kind))
        stmt = stmt.order_by(col(ForgeCredential.id).asc()).offset(offset).limit(limit)
        async with self._session_scope(write=False) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [forge_credential_to_record(row) for row in rows]

    async def count_forge_credentials(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        auth_kind: CredentialAuthKind | None = None,
    ) -> int:
        stmt = select(func.count(col(ForgeCredential.id)))
        if forge is not None:
            stmt = stmt.where(col(ForgeCredential.forge) == validate_credential_forge(forge))
        if auth_kind is not None:
            stmt = stmt.where(col(ForgeCredential.auth_kind) == validate_credential_auth_kind(auth_kind))
        async with self._session_scope(write=False) as session:
            return int((await session.execute(stmt)).scalar_one() or 0)

    async def get_forge_credential_usage_counts(self, credential_ids: Sequence[int]) -> dict[int, tuple[int, int]]:
        unique_ids = sorted({int(cid) for cid in credential_ids})
        if not unique_ids:
            return {}
        counts_repos = {cid: 0 for cid in unique_ids}
        counts_sources = {cid: 0 for cid in unique_ids}
        async with self._session_scope(write=False) as session:
            repo_rows = (
                await session.execute(
                    select(col(Repo.credential_profile_id), func.count(col(Repo.id)))
                    .where(col(Repo.credential_profile_id).in_(unique_ids))
                    .group_by(col(Repo.credential_profile_id))
                )
            ).all()
            for cid, cnt in repo_rows:
                if cid is not None:
                    counts_repos[int(cid)] = int(cnt)
            src_rows = (
                await session.execute(
                    select(col(DiscoverySource.credential_profile_id), func.count(col(DiscoverySource.id)))
                    .where(col(DiscoverySource.credential_profile_id).in_(unique_ids))
                    .group_by(col(DiscoverySource.credential_profile_id))
                )
            ).all()
            for cid, cnt in src_rows:
                if cid is not None:
                    counts_sources[int(cid)] = int(cnt)
        return {cid: (counts_repos[cid], counts_sources[cid]) for cid in unique_ids}

    async def get_forge_credentials_by_ids(self, credential_ids: Sequence[int]) -> dict[int, ForgeCredentialRecord]:
        unique_ids = sorted({int(cid) for cid in credential_ids})
        if not unique_ids:
            return {}
        async with self._session_scope(write=False) as session:
            rows = (
                (await session.execute(select(ForgeCredential).where(col(ForgeCredential.id).in_(unique_ids))))
                .scalars()
                .all()
            )
            return {int(row.id): forge_credential_to_record(row) for row in rows if row.id is not None}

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
        merged_name = name
        try:
            async with self._session_scope(write=True) as session:
                row = (
                    await session.execute(
                        select(ForgeCredential).where(col(ForgeCredential.id) == credential_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise KeyError(f"Credential profile {credential_id} not found.")
                merged_name = row.name if name is None else validate_credential_name(name)
                merged_auth_kind = row.auth_kind if auth_kind is None else validate_credential_auth_kind(auth_kind)
                merged_api_base = (
                    None if clear_api_base_url else (api_base_url if api_base_url is not None else row.api_base_url)
                )
                merged_token_env = None if clear_token_env else (token_env if token_env is not None else row.token_env)
                merged_app_id = (
                    None if clear_github_app_id else (github_app_id if github_app_id is not None else row.github_app_id)
                )
                merged_install_id = (
                    None
                    if clear_github_app_installation_id
                    else (
                        github_app_installation_id
                        if github_app_installation_id is not None
                        else row.github_app_installation_id
                    )
                )
                merged_key_env = (
                    None
                    if clear_github_app_private_key_env
                    else (
                        github_app_private_key_env
                        if github_app_private_key_env is not None
                        else row.github_app_private_key_env
                    )
                )
                merged_key_file = (
                    None
                    if clear_github_app_private_key_file
                    else (
                        github_app_private_key_file
                        if github_app_private_key_file is not None
                        else row.github_app_private_key_file
                    )
                )
                norm_api_base, norm_token_env, app_cfg = validate_forge_credential_profile(
                    forge=row.forge,
                    auth_kind=merged_auth_kind,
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
                row.name = merged_name
                row.auth_kind = merged_auth_kind
                row.api_base_url = norm_api_base
                row.token_env = norm_token_env
                row.github_app_id = app_cfg.app_id if app_cfg is not None else None
                row.github_app_installation_id = app_cfg.installation_id if app_cfg is not None else None
                row.github_app_private_key_env = app_cfg.private_key_env if app_cfg is not None else None
                row.github_app_private_key_file = app_cfg.private_key_file if app_cfg is not None else None
                row.updated_at = _utc_now()
                await session.flush()
                return forge_credential_to_record(row)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise ValueError(f"Credential profile name '{merged_name}' already exists.") from exc
            if _is_check_violation(exc):
                cname = _integrity_constraint_name(exc)
                suffix = f" ({cname})" if cname else ""
                raise ValueError(
                    f"Invalid credential profile {credential_id}: database check constraint violated{suffix}."
                ) from exc
            raise

    async def delete_forge_credential(self, credential_id: int) -> bool:
        try:
            async with self._session_scope(write=True) as session:
                row = (
                    await session.execute(
                        select(ForgeCredential).where(col(ForgeCredential.id) == credential_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if row is None:
                    return False
                repos_cnt = int(
                    (
                        await session.execute(
                            select(func.count(col(Repo.id))).where(col(Repo.credential_profile_id) == credential_id)
                        )
                    ).scalar_one()
                    or 0
                )
                sources_cnt = int(
                    (
                        await session.execute(
                            select(func.count(col(DiscoverySource.id))).where(
                                col(DiscoverySource.credential_profile_id) == credential_id
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                if repos_cnt > 0 or sources_cnt > 0:
                    raise CredentialInUseError(
                        f"Credential profile {credential_id} is in use by {repos_cnt} repo(s) "
                        f"and {sources_cnt} discovery source(s); reassign them before deleting."
                    )
                await session.execute(delete(ForgeCredential).where(col(ForgeCredential.id) == credential_id))
                return True
        except IntegrityError as exc:
            if _is_foreign_key_violation(exc):
                raise CredentialInUseError(
                    f"Credential profile {credential_id} is still referenced by repositories or discovery sources."
                ) from exc
            raise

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
        topics = list(validate_topic_filter(list(topic_filter)))
        clean_inc = validate_safe_regex(include_regex, label="include_regex")
        clean_exc = validate_safe_regex(exclude_regex, label="exclude_regex")
        validate_discovery_bounds(sync_interval_seconds=sync_interval_seconds)
        now = _utc_now()
        try:
            async with self._session_scope(write=True) as session:
                await self._validate_profile_in_session(
                    session,
                    credential_profile_id=credential_profile_id,
                    forge=valid_forge,
                    label="discovery source",
                )
                row = DiscoverySource(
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
                session.add(row)
                await session.flush()
                return discovery_source_to_record(row)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise ValueError(f"Discovery source '{valid_forge}:{norm_org}' already exists.") from exc
            if _is_foreign_key_violation(exc):
                raise ValueError(f"Credential profile {credential_profile_id} not found.") from exc
            if _is_check_violation(exc):
                cname = _integrity_constraint_name(exc)
                suffix = f" ({cname})" if cname else ""
                raise ValueError(
                    f"Invalid discovery source '{valid_forge}:{norm_org}': database check constraint violated{suffix}."
                ) from exc
            raise

    async def get_discovery_source(self, source_id: int) -> DiscoverySourceRecord | None:
        async with self._session_scope(write=False) as session:
            row = (
                await session.execute(select(DiscoverySource).where(col(DiscoverySource.id) == source_id))
            ).scalar_one_or_none()
            return discovery_source_to_record(row) if row is not None else None

    async def list_discovery_sources(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        enabled_only: bool | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[DiscoverySourceRecord]:
        stmt = select(DiscoverySource)
        if forge is not None:
            stmt = stmt.where(col(DiscoverySource.forge) == validate_discovery_forge(forge))
        if enabled_only is not None:
            stmt = stmt.where(col(DiscoverySource.enabled).is_(enabled_only))
        stmt = stmt.order_by(col(DiscoverySource.id).asc()).offset(offset).limit(limit)
        async with self._session_scope(write=False) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [discovery_source_to_record(row) for row in rows]

    async def count_discovery_sources(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        enabled_only: bool | None = None,
    ) -> int:
        stmt = select(func.count(col(DiscoverySource.id)))
        if forge is not None:
            stmt = stmt.where(col(DiscoverySource.forge) == validate_discovery_forge(forge))
        if enabled_only is not None:
            stmt = stmt.where(col(DiscoverySource.enabled).is_(enabled_only))
        async with self._session_scope(write=False) as session:
            return int((await session.execute(stmt)).scalar_one() or 0)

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
        validate_discovery_bounds(sync_interval_seconds=sync_interval_seconds)
        topics_list = list(validate_topic_filter(list(topic_filter))) if topic_filter is not None else None
        clean_inc = None if clear_include_regex else validate_safe_regex(include_regex, label="include_regex")
        clean_exc = None if clear_exclude_regex else validate_safe_regex(exclude_regex, label="exclude_regex")
        try:
            async with self._session_scope(write=True) as session:
                row = (
                    await session.execute(
                        select(DiscoverySource).where(col(DiscoverySource.id) == source_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if row is None:
                    raise KeyError(f"Discovery source {source_id} not found.")
                if not clear_credential_profile_id and credential_profile_id is not None:
                    await self._validate_profile_in_session(
                        session,
                        credential_profile_id=credential_profile_id,
                        forge=row.forge,
                        label="discovery source",
                    )
                if clear_api_base_url:
                    row.api_base_url = None
                elif api_base_url is not None:
                    row.api_base_url = api_base_url
                if clear_token_env:
                    row.token_env = None
                elif token_env is not None:
                    row.token_env = token_env
                if clear_credential_profile_id:
                    row.credential_profile_id = None
                elif credential_profile_id is not None:
                    row.credential_profile_id = credential_profile_id
                if clear_webhook_token_env:
                    row.webhook_token_env = None
                elif webhook_token_env is not None:
                    row.webhook_token_env = webhook_token_env
                if clear_webhook_secret_env:
                    row.webhook_secret_env = None
                elif webhook_secret_env is not None:
                    row.webhook_secret_env = webhook_secret_env
                if require_eidos_dir is not None:
                    row.require_eidos_dir = require_eidos_dir
                if topics_list is not None:
                    row.topic_filter = topics_list
                if clear_include_regex:
                    row.include_regex = None
                elif include_regex is not None:
                    row.include_regex = clean_inc
                if clear_exclude_regex:
                    row.exclude_regex = None
                elif exclude_regex is not None:
                    row.exclude_regex = clean_exc
                if default_index_enabled is not None:
                    row.default_index_enabled = default_index_enabled
                if auto_provision_webhook is not None:
                    row.auto_provision_webhook = auto_provision_webhook
                if sync_interval_seconds is not None:
                    row.sync_interval_seconds = sync_interval_seconds
                if enabled is not None:
                    row.enabled = enabled
                now = _utc_now()
                if row.enabled and row.sync_interval_seconds > 0 and row.next_sync_at is None:
                    row.next_sync_at = now
                row.updated_at = now
                await session.flush()
                return discovery_source_to_record(row)
        except IntegrityError as exc:
            if _is_foreign_key_violation(exc):
                raise ValueError(f"Credential profile {credential_profile_id} not found.") from exc
            if _is_check_violation(exc):
                cname = _integrity_constraint_name(exc)
                suffix = f" ({cname})" if cname else ""
                raise ValueError(
                    f"Invalid discovery source {source_id}: database check constraint violated{suffix}."
                ) from exc
            raise

    async def delete_discovery_source(self, source_id: int) -> bool:
        async with self._session_scope(write=True) as session:
            res = cast(
                CursorResult[Any],
                await session.execute(delete(DiscoverySource).where(col(DiscoverySource.id) == source_id)),
            )
            return (res.rowcount or 0) > 0

    async def request_discovery_source_sync(self, source_id: int) -> DiscoverySourceRecord:
        now = _utc_now()
        async with self._session_scope(write=True) as session:
            row = (
                await session.execute(
                    select(DiscoverySource).where(col(DiscoverySource.id) == source_id).with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                raise KeyError(f"Discovery source {source_id} not found.")
            row.sync_requested_at = now
            row.next_sync_at = now
            row.updated_at = now
            await session.flush()
            return discovery_source_to_record(row)


__all__ = ["PostgresApiIndexRepository"]
