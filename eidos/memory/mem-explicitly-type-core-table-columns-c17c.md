---
type: agent/memory
id: MEM-EXPLICITLY-TYPE-CORE-TABLE-COLUMNS-C17C
title: Explicitly type Core table columns for Psycopg v3 JSONB and pin advisory locks on AsyncConnection
category: feedback
status: active
summary: "Always declare explicit SQLAlchemy column types (especially JSONB(astext_type=Text()), BigInteger(), Boolean(), Integer(), DateTime(timezone=True), Text()) on metadata-free sa.table(...) descriptors; untyped..."
targets:
  entities:
    - CMP-WORKER-INDEXER-DB
    - CMP-WORKER-INDEXER-REPOSITORY
  paths:
    - apps/worker-indexer/src/worker_indexer/db/models.py
    - apps/worker-indexer/src/worker_indexer/repositories/postgres.py
verified_at: "2027-01-01"
verified_commit: aacec4c1f24b0415509977f616aff93e2228aec6
---
# Memory: Explicitly type Core table columns for Psycopg v3 JSONB and pin advisory locks on AsyncConnection

## Guidance

Always declare explicit SQLAlchemy column types (especially JSONB(astext_type=Text()), BigInteger(), Boolean(), Integer(), DateTime(timezone=True), Text()) on metadata-free sa.table(...) descriptors; untyped sa.column() defaults to NullType and crashes Psycopg v3 on Python dict/list JSONB binds. For session-level pg_try_advisory_lock in session_factory paths, delegate to session.bind.connect() (AsyncConnection) and commit right after acquire—calling AsyncSession.commit() releases the pooled connection mid-lock.

## Why

Untyped sa.column('details') failed on the first discovered repo audit insert in live PostgreSQL 18 (Psycopg v3), and session-level advisory locks require a pinned connection committed out of 'idle in transaction'.
