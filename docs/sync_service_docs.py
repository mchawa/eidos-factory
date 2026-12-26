#!/usr/bin/env python3
"""Sync per-service and per-package Diátaxis docs into docs/src/services/ for Zensical builds.

Each workspace member owns its own Diátaxis docs under `<member>/docs/`. Because Zensical does not
follow directory symlinks inside `docs_dir`, this script mirrors those directories into the
gitignored `docs/src/services/` staging tree right before `zensical build`.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TARGET_ROOT = REPO_ROOT / "docs" / "src" / "services"

SERVICE_DOCS: dict[str, Path] = {
    "factory-core": REPO_ROOT / "packages" / "factory-core" / "docs",
    "intake": REPO_ROOT / "apps" / "intake" / "docs",
    "index-service": REPO_ROOT / "apps" / "index-service" / "docs",
    "console-api": REPO_ROOT / "apps" / "console-api" / "docs",
    "worker": REPO_ROOT / "apps" / "worker" / "docs",
    "console": REPO_ROOT / "apps" / "console" / "docs",
}


REQUIRED_DIATAXIS_PAGES = (
    "index.md",
    "how-to/index.md",
    "reference/index.md",
    "explanation/index.md",
)


def sync_service_docs(*, check_only: bool = False) -> int:
    """Copy each workspace member's docs/ tree into docs/src/services/<slug>/."""
    missing: list[str] = []
    for slug, path in SERVICE_DOCS.items():
        if not path.is_dir():
            missing.append(f"{slug}: {path}")
            continue
        for rel in REQUIRED_DIATAXIS_PAGES:
            page = path / rel
            if not page.is_file():
                missing.append(f"{slug}: {page}")
    if missing:
        print("Missing service/package Diátaxis docs:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1

    if check_only:
        return 0

    if TARGET_ROOT.exists():
        shutil.rmtree(TARGET_ROOT)
    TARGET_ROOT.mkdir(parents=True, exist_ok=True)

    for slug, source_dir in SERVICE_DOCS.items():
        dest_dir = TARGET_ROOT / slug
        shutil.copytree(source_dir, dest_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(sync_service_docs(check_only="--check" in sys.argv[1:]))
