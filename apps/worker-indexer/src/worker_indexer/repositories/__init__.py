"""Service-owned PostgreSQL 18 repository subpackage for worker-indexer."""

from __future__ import annotations

from worker_indexer.repositories.postgres import PostgresWorkerIndexerRepository
from worker_indexer.repositories.protocol import WorkerIndexerRepository

__all__ = [
    "PostgresWorkerIndexerRepository",
    "WorkerIndexerRepository",
]
