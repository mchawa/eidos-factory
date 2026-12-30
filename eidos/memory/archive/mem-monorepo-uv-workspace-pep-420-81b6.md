---
type: agent/memory
id: MEM-MONOREPO-UV-WORKSPACE-PEP-420-81B6
title: "Monorepo uv workspace, standalone packages, and per-app Dockerfile gotchas"
category: project
status: archived
summary: "Distinct package roots, 5 src roots in ruff.src, own-service Dockerfile copies, and **/Dockerfile* in DEFAULT_PROTECTED_PATHS."
targets:
  entities:
    - SYS-EIDOS-FACTORY
    - CNT-FACTORY-CLI
    - CMP-FACTORY-CLI-APP
    - CMP-FACTORY-CONFIG-SCHEMA
  paths:
    - pyproject.toml
    - packages/factory-core/src/factory_core/config/schema.py
    - apps/intake/Dockerfile
    - packages/factory-core/src/factory_core/cli.py
verified_at: "2026-12-26"
verified_commit: 7316df78c603e61a754882df4db0fbf50c28d002
---
# Memory: Monorepo uv workspace, standalone packages, and per-app Dockerfile gotchas

## Guidance

Keep distinct package roots (factory_core, intake, index_service, console_api, worker) with zero cross-service imports, list all 5 src roots in [tool.ruff].src, copy only factory-core plus the owning service src in each per-app Dockerfile (keeping all 5 member pyproject.toml files for uv sync --frozen), and guard **/Dockerfile* in DEFAULT_PROTECTED_PATHS / PostgreSQL factory_settings (factory.yaml is retired).

## Why

Discovered during DLT-2026-012 polyglot monorepo restructuring (ruff isort 38-file churn without [tool.ruff].src, uv workspace resolution requiring all member manifests, and adversarial audit catching retired docker/** protectedPaths glob).
