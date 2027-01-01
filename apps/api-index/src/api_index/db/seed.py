"""Idempotent first-boot seeding for api-index singleton server_settings defaults."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col

from api_index.db.models import ServerSettings
from api_index.repositories.protocol import ApiIndexRepository
from factory_core.db.engine import create_session_factory, settings_to_record
from factory_core.db.types import ServerSettingsRecord, _utc_now


async def seed_server_defaults_in_session(
    session: Any,
    *,
    public_api_url: str | None = None,
    enable_embeddings: bool = True,
) -> ServerSettingsRecord:
    """Atomically seed the singleton server_settings row inside an active DB transaction without overwriting customizations."""
    now = _utc_now()
    stmt = (
        pg_insert(ServerSettings)
        .values(
            id=1,
            enable_embeddings=enable_embeddings,
            default_history_depth=500,
            default_max_snapshots=5,
            default_poll_interval_seconds=300,
            public_api_url=public_api_url,
            default_rate_limit_rpm=120,
            presigned_redirect_enabled=False,
            presigned_ttl_seconds=300,
            portal_enabled=False,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=[col(ServerSettings.id)])
    )
    await session.execute(stmt)
    row = (await session.execute(select(ServerSettings).where(col(ServerSettings.id) == 1))).scalar_one()
    return settings_to_record(row)


async def seed_server_defaults_for_engine(
    engine: AsyncEngine,
    *,
    public_api_url: str | None = None,
    enable_embeddings: bool = True,
) -> ServerSettingsRecord:
    """Atomically seed singleton server_settings defaults using a SQLAlchemy AsyncEngine."""
    session_factory = create_session_factory(engine)
    async with session_factory() as session, session.begin():
        return await seed_server_defaults_in_session(
            session,
            public_api_url=public_api_url,
            enable_embeddings=enable_embeddings,
        )


async def seed_server_defaults(
    target: ApiIndexRepository | AsyncEngine,
    *,
    public_api_url: str | None = None,
    enable_embeddings: bool = True,
) -> ServerSettingsRecord:
    """Ensure singleton server_settings defaults exist on an AsyncEngine or ApiIndexRepository."""
    if isinstance(target, AsyncEngine):
        return await seed_server_defaults_for_engine(
            target,
            public_api_url=public_api_url,
            enable_embeddings=enable_embeddings,
        )
    existing = await target.get_server_settings()
    if existing is not None:
        return existing
    return await target.update_server_settings(
        enable_embeddings=enable_embeddings,
        default_history_depth=500,
        default_max_snapshots=5,
        default_poll_interval_seconds=300,
        public_api_url=public_api_url,
        default_rate_limit_rpm=120,
        presigned_redirect_enabled=False,
        presigned_ttl_seconds=300,
        portal_enabled=False,
    )


__all__ = [
    "seed_server_defaults",
    "seed_server_defaults_for_engine",
    "seed_server_defaults_in_session",
]
