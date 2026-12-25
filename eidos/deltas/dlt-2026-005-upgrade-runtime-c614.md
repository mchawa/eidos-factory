---
type: delta/mutation
id: DLT-2026-005-UPGRADE-RUNTIME-C614
title: "Upgrade runtime to Python 3.14, Alembic, orjson, and fastyaml-rs"
status: applied
intent:
  kind: enabler
  motivation: "Align eidos-factory with Python 3.14, versioned Alembic/SQLAlchemy asyncpg PostgreSQL migrations, orjson serialization, and fastyaml-rs YAML 1.2.2 parsing."
mutations:
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Add Alembic revisions (0001, 0002) driven by single-source migrations/*.sql over postgresql+asyncpg://, migrate.py helpers, orjson audit JSONB serialization, DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE, and INV-DB-ALEMBIC-MIGRATIONS."
    expect:
      frontmatter:
        runtime: "Python 3.14 / PostgreSQL / Alembic / SQLAlchemy asyncio / asyncpg / orjson"
        decisions.id:
          - "DEC-DB-ALEMBIC-SQL-SINGLE-SOURCE"
        invariants.id:
          - "INV-DB-ALEMBIC-MIGRATIONS"
      body:
        contains:
          - "build_alembic_config"
          - "normalize_asyncpg_url"
          - "split_sql_statements"
  - operation: add
    target: INV-DB-ALEMBIC-MIGRATIONS
    details: "Bind INV-DB-ALEMBIC-MIGRATIONS to tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy."
    expect:
      frontmatter:
        rule: "Alembic"
        test_binding: "tests/test_migrations.py::test_alembic_migrations_offline_sql_and_stack_policy"
  - operation: modify
    target: CNT-FACTORY-CONFIG
    details: "Replace PyYAML with fastyaml-rs (YAML 1.2.2), duplicate-key lint rejection, and single-document enforcement; record DEC-CONFIG-FASTYAML-LINT."
    expect:
      frontmatter:
        runtime: "Python 3.14 / Pydantic v2 / fastyaml-rs"
        decisions.id:
          - "DEC-CONFIG-FASTYAML-LINT"
      body:
        contains:
          - "fastyaml-rs"
  - operation: modify
    target: CNT-FACTORY-CLI
    details: "Upgrade runtime to Python 3.14/orjson and expose db_upgrade."
    expect:
      frontmatter:
        runtime: "Python 3.14 / Typer / Rich / orjson"
      body:
        contains:
          - "db_upgrade"
  - operation: modify
    target: CMP-FACTORY-CLI-APP
    details: "Document db_upgrade on CMP-FACTORY-CLI-APP Public Surface."
    expect:
      body:
        contains:
          - "db_upgrade"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.6.0 and specify eidos-factory db-upgrade."
    expect:
      frontmatter:
        version: "0.6.0"
      body:
        contains:
          - "eidos-factory db-upgrade"
  - operation: modify
    target: CNT-FACTORY-ADAPTERS
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14 / subprocess / JSON-RPC 2.0 stdio"
  - operation: modify
    target: CNT-FACTORY-FORGE-BROKER
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14 / httpx"
  - operation: modify
    target: CNT-FACTORY-GATEKEEPER
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14"
  - operation: modify
    target: CNT-FACTORY-INDEX-SERVICE
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14 / Starlette / Eidos CLI"
  - operation: modify
    target: CNT-FACTORY-INTAKE
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14 / Starlette / Uvicorn"
  - operation: modify
    target: CNT-FACTORY-METRICS
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14"
  - operation: modify
    target: CNT-FACTORY-RUNNER
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14 / Git / Docker"
  - operation: modify
    target: CNT-FACTORY-SCHEDULER
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Update runtime floor to Python 3.14."
    expect:
      frontmatter:
        runtime: "Python 3.14 / Temporal SDK (MIT)"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Update Technical Profile to Python 3.14, fastyaml-rs, orjson, Alembic, and SQLAlchemy[asyncio]."
    expect:
      body:
        contains:
          - "Python 3.14"
          - "fastyaml-rs"
          - "orjson"
          - "alembic"
vcs:
  branch: main
  base_commit: 47e5c933878c117d8351c0a14f35f7e560f56dbd
---
# SpecDelta: Upgrade runtime to Python 3.14, Alembic, orjson, and fastyaml-rs

## Problem Statement
`eidos-factory` previously targeted Python 3.11+ (CI/Docker on 3.12), used PyYAML and stdlib `json`, and relied on raw `/docker-entrypoint-initdb.d/` SQL mounts and manual `psql` commands instead of versioned Alembic migrations.

## Proposed Specification Changes
- Pin Python `3.14` across `.python-version`, `pyproject.toml` (`requires-python = ">=3.14"`, `ty` `3.14`, `ruff` `py313` to keep parenthesized `except (A, B):` for `eidos-ai` <3.14 AST parsing), `.github/workflows/ci.yml`, `docker/Dockerfile`, `docker/Dockerfile.control-plane`, `eidos/system.md`, and all `CNT-*` specs.
- Add Alembic (`alembic>=1.14.0`, MIT) and `sqlalchemy[asyncio]>=2.0.36` (MIT; transitive `greenlet` MIT AND PSF-2.0) over `asyncpg` in `CNT-FACTORY-DB` with `alembic.ini`, `src/eidos_factory/db/migrate.py`, `src/eidos_factory/db/alembic/env.py`, revisions `0001`/`0002` executing single-source `migrations/*.sql`, `eidos-factory db-upgrade` in `CTR-FACTORY-CLI` (`0.6.0`), and a Compose one-shot `migrate` service. Pre-existing `initdb.d`/`psql` databases must run `alembic stamp 0002` (or `0001` if only `001` ran) once before running `db-upgrade`.
- Replace stdlib `json` across `src/eidos_factory/` with `orjson>=3.10.0` (`MPL-2.0 AND (Apache-2.0 OR MIT)`). **One-time hash epoch:** `orjson.dumps(..., OPT_SORT_KEYS)` emits raw UTF-8 rather than `ensure_ascii=True` escapes, so drain in-flight Option 1 PRs and staged `PatchArtifactStore` artifacts containing non-ASCII text before upgrading; `contract_hash.py` explicitly rejects `NaN`/`Infinity` floats so they cannot collide with `null`.
- Replace PyYAML with `fastyaml-rs>=0.8.0` (`MIT OR Apache-2.0`, YAML 1.2.2) in `src/eidos_factory/config/loader.py` (with `fast_yaml.lint.lint` duplicate-key rejection and single-document enforcement) and `tests/test_deploy_manifests.py`.

## Implementation Plan
1. **Runtime & Dependency Pins**: Update `.python-version`, `pyproject.toml`, `uv.lock`, `.github/workflows/ci.yml`, `docker/Dockerfile`, `docker/Dockerfile.control-plane` (`covered via CNT-*` runtime updates and `INV-DB-ALEMBIC-MIGRATIONS`).
2. **Alembic Migrations**: Add `alembic.ini`, `src/eidos_factory/db/migrate.py`, `src/eidos_factory/db/alembic/{env.py,script.py.mako,versions/0001_initial_schema.py,versions/0002_approval_index_and_metrics.py}`, export helpers in `src/eidos_factory/db/__init__.py`, add `db_upgrade` in `src/eidos_factory/cli.py`, and replace Compose `initdb.d` mounts with a `migrate` service in `deploy/compose/docker-compose.yml`.
3. **orjson & fastyaml-rs Migration**: Replace `json` imports with `orjson` across `src/eidos_factory/{adapters/goose.py,cli.py,db/repository.py,forge_broker/base.py,gatekeeper/contract_hash.py,index_service/service.py,intake/app.py,runner/docker_runner.py,workflows/executor.py}` (`body-only; covered via parent CNT-*`), and replace PyYAML with `fastyaml-rs` in `src/eidos_factory/config/loader.py` and `tests/test_deploy_manifests.py`.
4. **Docs, Specs & Verification**: Update `README.md`, `docs/design.md`, container/component/contract specs, add `tests/test_migrations.py` (`INV-DB-ALEMBIC-MIGRATIONS`) and extend `tests/test_config.py` / `tests/test_deploy_manifests.py`, verify `ruff`/`ty`/`pytest --cov`/`typos`/`uv lock --check`/`eidos delta verify`/`eidos drift`, run adversarial diff review, apply `DLT-2026-005`, commit, push, and confirm green CI.

## Non-Goals
- No change to `mchawa/eidos`.
- No ORM model rewrite of `FactoryStateStore` SQL queries (raw `asyncpg` remains the runtime repository driver).
- No live PostgreSQL, Docker, or Kubernetes execution claims in this environment.
