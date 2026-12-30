"""Service-owned PostgreSQL 18 repository layer for api-index."""

from __future__ import annotations

from api_index.repositories.postgres import PostgresApiIndexRepository
from api_index.repositories.protocol import ApiIndexRepository

__all__ = [
    "ApiIndexRepository",
    "PostgresApiIndexRepository",
]
