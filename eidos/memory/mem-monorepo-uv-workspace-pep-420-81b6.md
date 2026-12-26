---
type: agent/memory
id: MEM-MONOREPO-UV-WORKSPACE-PEP-420-81B6
title: "Monorepo uv workspace, PEP 420 namespace, and per-app Dockerfile gotchas"
category: project
status: active
summary: "Never add eidos_factory/__init__.py in workspace members, list all 5 src roots in [tool.ruff].src, copy all 5 member pyproject.toml files in per-app Dockerfiles, and guard **/Dockerfile* in factory.yaml."
targets:
  entities:
    - SYS-EIDOS-FACTORY
    - CNT-FACTORY-CLI
    - CMP-FACTORY-CLI-APP
  paths:
    - pyproject.toml
    - factory.yaml
    - packages/factory-core/src/eidos_factory/cli.py
    - apps/intake/Dockerfile
verified_at: "2026-12-25"
verified_commit: cf172deedcd2d242558e9592eb65c89ce9d1ea90
---
# Memory: Monorepo uv workspace, PEP 420 namespace, and per-app Dockerfile gotchas

## Guidance

1. Keep eidos_factory as a PEP 420 implicit namespace package (zero __init__.py directly under packages/*/src/eidos_factory/ or apps/*/src/eidos_factory/; import __version__ from eidos_factory.version). 2. List all 5 member src directories under [tool.ruff] src in root pyproject.toml so ruff isort keeps eidos_factory first-party. 3. In per-app Dockerfiles running uv sync --frozen --no-dev --package \<pkg>, copy root pyproject.toml, uv.lock, README.md, and ALL workspace member pyproject.toml files even when copying only that app's transitive src/ directories. 4. Keep cli.py lazy-importing uvicorn, temporalio, and apps/* modules so isolated app containers stay lean. 5. Guard **/Dockerfile, **/Dockerfile.*, and .dockerignore under x-eidos.protectedPaths in factory.yaml.

## Why

Discovered during DLT-2026-012 polyglot monorepo restructuring (ruff isort 38-file churn without [tool.ruff].src, uv workspace resolution requiring all member manifests, and adversarial audit catching retired docker/** protectedPaths glob).
