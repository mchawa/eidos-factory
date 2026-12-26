"""Architectural boundary test enforcing zero cross-service imports and peer dependencies."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

SERVICE_PACKAGES: dict[str, str] = {
    "intake": "intake",
    "index-service": "index_service",
    "console-api": "console_api",
    "worker": "worker",
}

SERVICE_DISTRIBUTIONS: dict[str, str] = {
    "intake": "eidos-factory-intake",
    "index-service": "eidos-factory-index-service",
    "console-api": "eidos-factory-console-api",
    "worker": "eidos-factory-worker",
}

ALL_APP_PACKAGES: frozenset[str] = frozenset(SERVICE_PACKAGES.values())
CORE_NON_CLI_SUBPACKAGES: tuple[str, ...] = (
    "adapters",
    "config",
    "contracts",
    "db",
    "forge_broker",
    "gatekeeper",
    "metrics",
    "runner",
    "scheduler",
)


def _normalize_dist_name(dep: str) -> str:
    name = dep.split(";")[0].split("@")[0].split("[")[0]
    for op in ("==", ">=", "<=", "~=", "!=", ">", "<"):
        name = name.split(op)[0]
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _iter_imported_roots(py_file: Path) -> list[tuple[int, str]]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name.split(".")[0]))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.lineno, node.module.split(".")[0]))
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
                found.append((node.lineno, arg0.split(".")[0]))
    return found


@pytest.mark.invariant
def test_no_cross_service_imports_or_peer_dependencies() -> None:
    """Verify INV-ARCH-NO-CROSS-SERVICE-IMPORTS across apps/*, factory-core, and workspace manifests."""
    violations: list[str] = []

    # 1. No service under apps/<svc>/src/ may import any sibling app package.
    for service_dir, own_pkg in SERVICE_PACKAGES.items():
        src_root = REPO_ROOT / "apps" / service_dir / "src" / own_pkg
        assert src_root.is_dir(), f"Missing service package directory: {src_root}"
        peer_pkgs = ALL_APP_PACKAGES - {own_pkg}
        for py_file in sorted(src_root.rglob("*.py")):
            for lineno, root in _iter_imported_roots(py_file):
                if root in peer_pkgs:
                    violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno} imports peer service '{root}'")

    # 2. No service pyproject.toml may declare a dependency on any sibling app distribution.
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

    # 3. factory_core library subpackages (everything except cli.py dispatchers) must never import apps/* packages.
    core_root = REPO_ROOT / "packages" / "factory-core" / "src" / "factory_core"
    for subpkg in CORE_NON_CLI_SUBPACKAGES:
        sub_dir = core_root / subpkg
        assert sub_dir.is_dir(), f"Missing factory_core subpackage: {sub_dir}"
        for py_file in sorted(sub_dir.rglob("*.py")):
            for lineno, root in _iter_imported_roots(py_file):
                if root in ALL_APP_PACKAGES:
                    violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno} imports app package '{root}'")

    # 4. factory_core.contracts must remain completely free of temporalio imports.
    contracts_dir = core_root / "contracts"
    for py_file in sorted(contracts_dir.rglob("*.py")):
        for lineno, root in _iter_imported_roots(py_file):
            if root == "temporalio":
                violations.append(f"{py_file.relative_to(REPO_ROOT)}:{lineno} imports 'temporalio'")

    assert violations == [], "Cross-service boundary violations:\n" + "\n".join(violations)
