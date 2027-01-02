"""Architectural boundary test enforcing zero cross-service imports, peer dependencies, and DB-free svc_embed."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

SERVICE_PACKAGES: dict[str, str] = {
    "api-index": "api_index",
    "svc-embed": "svc_embed",
    "worker-indexer": "worker_indexer",
}

SERVICE_DISTRIBUTIONS: dict[str, str] = {
    "api-index": "eidos-factory-api-index",
    "svc-embed": "eidos-factory-svc-embed",
    "worker-indexer": "eidos-factory-worker-indexer",
}

ALL_APP_PACKAGES: frozenset[str] = frozenset(SERVICE_PACKAGES.values())

FORBIDDEN_EMBED_DB_PREFIXES: tuple[str, ...] = (
    "factory_core.db",
    "sqlmodel",
    "sqlalchemy",
    "psycopg",
    "alembic",
)


def _normalize_dist_name(dep: str) -> str:
    name = dep.split(";")[0].split("@")[0].split("[")[0]
    for op in ("==", ">=", "<=", "~=", "!=", ">", "<"):
        name = name.split(op)[0]
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _iter_imported_modules(py_file: Path) -> list[tuple[int, str]]:
    """Return (lineno, dotted_module_name) for static and dynamic Python imports."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.lineno, node.module))
            for alias in node.names:
                if alias.name != "*":
                    found.append((node.lineno, f"{node.module}.{alias.name}"))
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            arg0 = node.args[0].value
            if isinstance(arg0, str) and (
                (isinstance(node.func, ast.Name) and node.func.id == "__import__")
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "import_module"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "importlib"
                )
            ):
                found.append((node.lineno, arg0))
    return found


def _matches_prefix(module_name: str, prefixes: tuple[str, ...]) -> bool:
    return any(module_name == prefix or module_name.startswith(f"{prefix}.") for prefix in prefixes)


@pytest.mark.invariant
def test_no_cross_service_imports_or_peer_dependencies() -> None:
    """Verify INV-ARCH-NO-CROSS-SERVICE-IMPORTS across apps/{api-index,svc-embed,worker-indexer}/, factory-core, and DB-free svc_embed."""
    violations: list[str] = []

    # 1. No service under apps/<svc>/src/ or apps/<svc>/alembic/migrations/ may import any sibling app package.
    alembic_scanned = 0
    for service_dir, own_pkg in SERVICE_PACKAGES.items():
        src_root = REPO_ROOT / "apps" / service_dir / "src" / own_pkg
        assert src_root.is_dir(), f"Missing service package directory: {src_root}"
        peer_pkgs = ALL_APP_PACKAGES - {own_pkg}
        for py_file in sorted(src_root.rglob("*.py")):
            for lineno, mod in _iter_imported_modules(py_file):
                root = mod.split(".")[0]
                if root in peer_pkgs:
                    violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno} imports peer service '{root}'")

        migrations_root = REPO_ROOT / "apps" / service_dir / "alembic" / "migrations"
        if service_dir == "svc-embed":
            if (REPO_ROOT / "apps" / service_dir / "alembic").exists():
                violations.append("apps/svc-embed/alembic must not exist (svc-embed is strictly DB-free)")
            continue
        assert migrations_root.is_dir(), f"Missing migrations directory: {migrations_root}"
        migration_files = sorted(migrations_root.rglob("*.py"))
        assert migration_files, f"Expected Python migration files under {migrations_root}"
        for py_file in migration_files:
            alembic_scanned += 1
            for lineno, mod in _iter_imported_modules(py_file):
                root = mod.split(".")[0]
                if root in peer_pkgs:
                    violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno} imports peer service '{root}'")
    assert alembic_scanned >= 2, "Expected alembic/migrations Python files across DB-backed services"

    # 2. No service pyproject.toml may declare a dependency or uv.sources entry on any sibling app distribution,
    #    and apps/svc-embed/pyproject.toml must NEVER request eidos-factory-core[db] or any SQL driver.
    db_driver_dists = {"alembic", "sqlalchemy", "sqlmodel", "psycopg"}
    for service_dir, own_dist in SERVICE_DISTRIBUTIONS.items():
        pyproject_path = REPO_ROOT / "apps" / service_dir / "pyproject.toml"
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        deps: list[str] = list(data.get("project", {}).get("dependencies", []))
        for opt_deps in data.get("project", {}).get("optional-dependencies", {}).values():
            deps.extend(opt_deps)
        for group_deps in data.get("dependency-groups", {}).values():
            deps.extend(group_deps)
        normalized_deps = {_normalize_dist_name(dep) for dep in deps}
        peer_dists = set(SERVICE_DISTRIBUTIONS.values()) - {own_dist}
        bad_dists = sorted(normalized_deps & peer_dists)
        if bad_dists:
            violations.append(f"{pyproject_path.relative_to(REPO_ROOT)} depends on peer services: {bad_dists}")
        uv_sources = {_normalize_dist_name(k) for k in data.get("tool", {}).get("uv", {}).get("sources", {})}
        bad_sources = sorted(uv_sources & peer_dists)
        if bad_sources:
            violations.append(f"{pyproject_path.relative_to(REPO_ROOT)} declares uv.sources for peers: {bad_sources}")

        if service_dir == "svc-embed":
            compact_deps = [re.sub(r"\s+", "", str(dep).lower()) for dep in deps]
            if any(
                "eidos-factory-core[" in dep and "db" in dep.split("[", 1)[1].split("]", 1)[0].split(",")
                for dep in compact_deps
            ):
                violations.append("apps/svc-embed/pyproject.toml must never request eidos-factory-core[db] extra")
            bad_db_deps = sorted(normalized_deps & db_driver_dists)
            if bad_db_deps:
                violations.append(f"apps/svc-embed/pyproject.toml declares forbidden DB dependencies: {bad_db_deps}")

    # 3. ZERO files anywhere under packages/factory-core/src/factory_core/ may import any apps/* package.
    core_root = REPO_ROOT / "packages" / "factory-core" / "src" / "factory_core"
    assert core_root.is_dir(), f"Missing factory_core root directory: {core_root}"
    assert not (core_root / "cli.py").exists(), "Retired factory_core/cli.py must not exist"
    core_py_files = sorted(core_root.rglob("*.py"))
    assert core_py_files
    for py_file in core_py_files:
        for lineno, mod in _iter_imported_modules(py_file):
            root = mod.split(".")[0]
            if root in ALL_APP_PACKAGES:
                violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno} imports app package '{root}'")

    # 4. svc_embed must remain 100% DB-free (zero factory_core.db / SQLModel / SQLAlchemy / Psycopg / Alembic imports).
    embed_root = REPO_ROOT / "apps" / "svc-embed" / "src" / "svc_embed"
    for py_file in sorted(embed_root.rglob("*.py")):
        for lineno, mod in _iter_imported_modules(py_file):
            if _matches_prefix(mod, FORBIDDEN_EMBED_DB_PREFIXES):
                violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno} imports forbidden DB module '{mod}'")

    assert violations == [], "Cross-service boundary violations:\n" + "\n".join(violations)
