---
type: agent/memory
id: MEM-MONOREPO-UV-WORKSPACE-PEP-420-81B6
title: "Monorepo uv workspace, standalone packages, and per-app Dockerfile gotchas"
category: project
status: active
summary: "Distinct package roots, 5 src roots in ruff.src, own-service Dockerfile copies, and **/Dockerfile* in protectedPaths."
targets:
  entities:
    - SYS-EIDOS-FACTORY
    - CNT-FACTORY-CLI
    - CMP-FACTORY-CLI-APP
  paths:
    - pyproject.toml
    - factory.yaml
    - apps/intake/Dockerfile
    - packages/factory-core/src/factory_core/cli.py
verified_at: "2026-12-26"
verified_commit: 1d53bf6d1ea20c01b69d340abf03c49fc8477188
---
# Memory: Monorepo uv workspace, standalone packages, and per-app Dockerfile gotchas

## Guidance

Keep distinct package roots (factory_core, intake, index_service, console_api, worker) with zero cross-service imports, list all 5 src roots in [tool.ruff].src, copy only factory-core plus the owning service src in each per-app Dockerfile (keeping all 5 member pyproject.toml files for uv sync --frozen), and guard **/Dockerfile* in factory.yaml.

## Why

Discovered during DLT-2026-012 polyglot monorepo restructuring (ruff isort 38-file churn without [tool.ruff].src, uv workspace resolution requiring all member manifests, and adversarial audit catching retired docker/** protectedPaths glob).
