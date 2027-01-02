"""Tests enforcing POL-ZERO-LLM-SDKS across workspace manifests, web-console package.json/pnpm-lock.yaml/TS imports, uv.lock, and Python src/ AST imports."""

from __future__ import annotations

import ast
import re
import tomllib
from collections import deque
from pathlib import Path
from typing import Any

import fast_yaml
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_LLM_PACKAGES: frozenset[str] = frozenset(
    {
        "openai",
        "anthropic",
        "@anthropic-ai/sdk",
        "google-generativeai",
        "google-genai",
        "@google/genai",
        "@google/generative-ai",
        "google-cloud-aiplatform",
        "vertexai",
        "mistralai",
        "cohere",
        "groq",
        "together",
        "replicate",
        "bedrock",
        "langchain",
        "langchain-core",
        "langchain-openai",
        "langchain-anthropic",
        "@langchain/core",
        "@langchain/openai",
        "@langchain/anthropic",
        "langgraph",
        "litellm",
        "llama-index",
        "llamaindex",
        "crewai",
        "autogen",
        "dspy",
        "dspy-ai",
        "pydantic-ai",
        "semantic-kernel",
        "smolagents",
        "agno",
        "ai",
        "@ai-sdk/openai",
        "@ai-sdk/anthropic",
        "@ai-sdk/google",
    }
)

FORBIDDEN_ML_ONNX_PACKAGES: frozenset[str] = frozenset(
    {
        "transformers",
        "huggingface-hub",
        "onnxruntime",
        "onnxruntime-gpu",
        "onnxruntime-node",
        "onnxruntime-web",
        "onnxruntime-common",
        "onnx",
        "tokenizers",
        "numpy",
        "sentence-transformers",
        "torch",
        "fastembed",
        "@huggingface/transformers",
        "@xenova/transformers",
    }
)

FORBIDDEN_WEB_PACKAGES: frozenset[str] = (
    FORBIDDEN_LLM_PACKAGES
    | FORBIDDEN_ML_ONNX_PACKAGES
    | frozenset(
        {
            "@ai-sdk/provider",
            "@ai-sdk/provider-utils",
            "@ai-sdk/mistral",
            "@ai-sdk/cohere",
            "ollama",
        }
    )
)

_JS_IMPORT_FROM_RE = re.compile(
    r"""(?:\bimport\b[^;"'`]*?\bfrom\s*|\bexport\b[^;"'`]*?\bfrom\s*|\bimport\s+)(['"])([^'"\n]+)\1"""
)
_JS_DYNAMIC_IMPORT_RE = re.compile(r"""\b(?:import|require)\s*\(\s*(['"])([^'"\n]+)\1\s*\)""")

SVC_EMBED_ALLOWED_DIRECT_ML_PACKAGES: frozenset[str] = frozenset({"onnxruntime", "tokenizers", "numpy"})
SVC_EMBED_ALLOWED_TRANSITIVE_ML_PACKAGES: frozenset[str] = frozenset(
    {"onnxruntime", "tokenizers", "numpy", "huggingface-hub"}
)

FORBIDDEN_LLM_IMPORT_PREFIXES: tuple[str, ...] = (
    "openai",
    "anthropic",
    "google.genai",
    "google.generativeai",
    "google.cloud.aiplatform",
    "vertexai",
    "mistralai",
    "cohere",
    "groq",
    "together",
    "replicate",
    "langchain",
    "langgraph",
    "litellm",
    "llama_index",
    "crewai",
    "autogen",
    "dspy",
    "pydantic_ai",
    "semantic_kernel",
    "smolagents",
    "agno",
)

FORBIDDEN_ML_ONNX_IMPORT_PREFIXES: tuple[str, ...] = (
    "transformers",
    "huggingface_hub",
    "onnxruntime",
    "onnx",
    "tokenizers",
    "numpy",
    "sentence_transformers",
    "torch",
    "fastembed",
)

SVC_EMBED_ALLOWED_ML_IMPORT_PREFIXES: tuple[str, ...] = ("onnxruntime", "tokenizers", "numpy")


def _normalize_dep_name(dep: str) -> str:
    name = dep.split(";")[0].split("@")[0].split("[")[0]
    for op in ("==", ">=", "<=", "~=", "!=", ">", "<"):
        name = name.split(op)[0]
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _matches_prefix(module_name: str, prefixes: tuple[str, ...]) -> bool:
    lowered = module_name.strip().lower()
    return any(lowered == prefix or lowered.startswith(f"{prefix}.") for prefix in prefixes)


def _is_forbidden_import(module_name: str, *, allow_svc_embed_onnx: bool = False) -> bool:
    if _matches_prefix(module_name, FORBIDDEN_LLM_IMPORT_PREFIXES):
        return True
    if allow_svc_embed_onnx and _matches_prefix(module_name, SVC_EMBED_ALLOWED_ML_IMPORT_PREFIXES):
        return False
    return _matches_prefix(module_name, FORBIDDEN_ML_ONNX_IMPORT_PREFIXES)


def _extract_pnpm_lock_package_name(raw_key: str) -> str:
    """Extract normalized npm package name from a pnpm-lock.yaml packages/snapshots key."""
    key = raw_key.strip().strip("'\"")
    if "(" in key:
        key = key.split("(", 1)[0]
    if key.startswith("/"):
        key = key.lstrip("/")
    if key.startswith("@"):
        # Scoped package: @scope/name@version (or @scope/name)
        second_at = key.find("@", 1)
        pkg = key[:second_at] if second_at != -1 else key
    else:
        pkg = key.split("@", 1)[0]
    return pkg.strip().lower().replace("_", "-")


def _normalize_js_import_package(specifier: str) -> str | None:
    """Normalize a bare JS/TS package import specifier to its npm package name, or None for local/builtin imports."""
    spec = specifier.strip()
    if not spec or spec.startswith((".", "/", "~", "#", "node:", "http:", "https:")):
        return None
    if spec.startswith("@"):
        parts = spec.split("/")
        if len(parts) < 2:
            return None
        return f"{parts[0]}/{parts[1]}".lower().replace("_", "-")
    return spec.split("/", 1)[0].lower().replace("_", "-")


def _strip_js_comments(source: str) -> str:
    """Strip JS/TS // and /* */ comments while preserving string literals and line numbers."""
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                i += 1
                if c == quote:
                    break
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i < n - 1 and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i = min(n, i + 2)
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _iter_js_ts_imported_packages(source: str) -> list[tuple[int, str]]:
    """Return (lineno, normalized_npm_pkg) pairs for static, re-export, dynamic import(), and require() statements."""
    cleaned = _strip_js_comments(source)
    hits: list[tuple[int, str]] = []
    for pattern in (_JS_IMPORT_FROM_RE, _JS_DYNAMIC_IMPORT_RE):
        for match in pattern.finditer(cleaned):
            pkg = _normalize_js_import_package(match.group(2))
            if pkg is not None:
                lineno = cleaned.count("\n", 0, match.start()) + 1
                hits.append((lineno, pkg))
    return hits


def _collect_pnpm_lock_packages(lock_data: dict[Any, Any]) -> set[str]:
    """Collect all direct and transitive package names recorded in pnpm-lock.yaml."""
    found: set[str] = set()
    importers = lock_data.get("importers")
    if isinstance(importers, dict):
        for importer in importers.values():
            if not isinstance(importer, dict):
                continue
            for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
                sec_map = importer.get(section)
                if isinstance(sec_map, dict):
                    for pkg_name in sec_map:
                        found.add(_extract_pnpm_lock_package_name(str(pkg_name)))
    for section in ("packages", "snapshots"):
        entries = lock_data.get(section)
        if isinstance(entries, dict):
            for key in entries:
                found.add(_extract_pnpm_lock_package_name(str(key)))
    return {p for p in found if p}


def _collect_manifest_deps(pyproject_data: dict[str, object]) -> set[str]:
    deps: list[str] = []
    project = pyproject_data.get("project")
    if isinstance(project, dict):
        raw_deps = project.get("dependencies", [])
        if isinstance(raw_deps, list):
            deps.extend(str(d) for d in raw_deps)
        opt = project.get("optional-dependencies", {})
        if isinstance(opt, dict):
            for opt_deps in opt.values():
                if isinstance(opt_deps, list):
                    deps.extend(str(d) for d in opt_deps)
    groups = pyproject_data.get("dependency-groups", {})
    if isinstance(groups, dict):
        for group_deps in groups.values():
            if isinstance(group_deps, list):
                deps.extend(str(d) for d in group_deps if isinstance(d, str))
    return {_normalize_dep_name(d) for d in deps}


def _transitive_lock_deps(lock_data: dict[str, object], root_package: str) -> set[str]:
    packages = lock_data.get("package", [])
    assert isinstance(packages, list)
    pkg_map: dict[str, dict[str, object]] = {}
    for pkg in packages:
        if isinstance(pkg, dict) and pkg.get("name"):
            pkg_map[_normalize_dep_name(str(pkg["name"]))] = pkg

    def _edges(pkg_name: str, extras: frozenset[str]) -> list[tuple[str, frozenset[str]]]:
        pkg = pkg_map.get(pkg_name)
        if pkg is None:
            return []
        raw_lists: list[object] = [pkg.get("dependencies", [])]
        opt = pkg.get("optional-dependencies")
        if isinstance(opt, dict):
            for extra_name in extras:
                if extra_name in opt:
                    raw_lists.append(opt[extra_name])
        out: list[tuple[str, frozenset[str]]] = []
        for raw_list in raw_lists:
            if not isinstance(raw_list, list):
                continue
            for entry in raw_list:
                if isinstance(entry, dict) and entry.get("name"):
                    dep_name = _normalize_dep_name(str(entry["name"]))
                    raw_extras = entry.get("extra")
                    dep_extras = (
                        frozenset(_normalize_dep_name(str(e)) for e in raw_extras)
                        if isinstance(raw_extras, list)
                        else frozenset()
                    )
                    out.append((dep_name, dep_extras))
        return out

    start_pkg = _normalize_dep_name(root_package)
    visited_states: set[tuple[str, frozenset[str]]] = set()
    visited_names: set[str] = set()
    queue: deque[tuple[str, frozenset[str]]] = deque([(start_pkg, frozenset())])
    while queue:
        cur_name, cur_extras = queue.popleft()
        state = (cur_name, cur_extras)
        if state in visited_states:
            continue
        visited_states.add(state)
        visited_names.add(cur_name)
        for dep_name, dep_extras in _edges(cur_name, cur_extras):
            if (dep_name, dep_extras) not in visited_states:
                queue.append((dep_name, dep_extras))
    return visited_names


@pytest.mark.invariant
def test_pyproject_contains_zero_llm_sdk_dependencies() -> None:
    """Verify INV-POL-ZERO-LLM-SDKS: zero LLM SDKs everywhere; direct Harrier ONNX deps isolated strictly to apps/svc-embed."""
    import orjson

    pyprojects = [
        REPO_ROOT / "pyproject.toml",
        *sorted((REPO_ROOT / "packages").glob("*/pyproject.toml")),
        *sorted((REPO_ROOT / "apps").glob("*/pyproject.toml")),
    ]
    assert len(pyprojects) == 5, f"Expected root + 4 Python workspace manifests, found {pyprojects}"

    all_manifest_deps: set[str] = set()
    for pyproject in pyprojects:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        manifest_deps = _collect_manifest_deps(data)
        all_manifest_deps |= manifest_deps

        llm_hits = sorted(manifest_deps & FORBIDDEN_LLM_PACKAGES)
        assert llm_hits == [], f"Forbidden LLM SDK dependencies in {pyproject.relative_to(REPO_ROOT)}: {llm_hits}"

        ml_hits = sorted(manifest_deps & FORBIDDEN_ML_ONNX_PACKAGES)
        if pyproject == REPO_ROOT / "apps/svc-embed/pyproject.toml":
            disallowed_ml = sorted(set(ml_hits) - SVC_EMBED_ALLOWED_DIRECT_ML_PACKAGES)
            assert disallowed_ml == [], f"Disallowed ML/ONNX deps in apps/svc-embed/pyproject.toml: {disallowed_ml}"
        else:
            assert ml_hits == [], (
                f"ML/ONNX SDK dependencies must stay isolated to apps/svc-embed ({pyproject.relative_to(REPO_ROOT)}): {ml_hits}"
            )

    web_console_pkg = REPO_ROOT / "apps/web-console/package.json"
    assert web_console_pkg.is_file(), "apps/web-console/package.json must exist"
    pkg_json = orjson.loads(web_console_pkg.read_bytes())
    web_deps: set[str] = set()
    for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        for pkg_name in pkg_json.get(section, {}):
            web_deps.add(str(pkg_name).strip().lower().replace("_", "-"))
    all_manifest_deps |= web_deps
    assert sorted(web_deps & FORBIDDEN_WEB_PACKAGES) == [], (
        f"Forbidden LLM/ML/ONNX deps in apps/web-console/package.json: {sorted(web_deps & FORBIDDEN_WEB_PACKAGES)}"
    )

    # Verify apps/web-console/pnpm-lock.yaml transitive packages contain zero LLM/ML/ONNX packages.
    pnpm_lock = REPO_ROOT / "apps/web-console/pnpm-lock.yaml"
    assert pnpm_lock.is_file(), "apps/web-console/pnpm-lock.yaml must exist to verify transitive JS policy"
    pnpm_lock_data = fast_yaml.safe_load(pnpm_lock.read_text(encoding="utf-8"))
    assert isinstance(pnpm_lock_data, dict), "pnpm-lock.yaml must parse as a YAML mapping"
    pnpm_locked_pkgs = _collect_pnpm_lock_packages(pnpm_lock_data)
    assert pnpm_locked_pkgs, "pnpm-lock.yaml must list resolved packages"
    pnpm_violations = sorted(pnpm_locked_pkgs & FORBIDDEN_WEB_PACKAGES)
    assert pnpm_violations == [], (
        f"Forbidden transitive LLM/ML/ONNX packages in apps/web-console/pnpm-lock.yaml: {pnpm_violations}"
    )

    # Verify apps/web-console/app/**/*.{ts,tsx} and server.mjs imports contain zero LLM/ML/ONNX packages.
    web_app_dir = REPO_ROOT / "apps/web-console/app"
    assert web_app_dir.is_dir(), "apps/web-console/app directory must exist"
    web_source_files = sorted(
        [*web_app_dir.rglob("*.ts"), *web_app_dir.rglob("*.tsx"), REPO_ROOT / "apps/web-console/server.mjs"]
    )
    assert web_source_files, "Expected TypeScript/JS files under apps/web-console/"
    web_import_violations: list[str] = []
    for js_file in web_source_files:
        for lineno, pkg in _iter_js_ts_imported_packages(js_file.read_text(encoding="utf-8")):
            if pkg in FORBIDDEN_WEB_PACKAGES:
                web_import_violations.append(f"{js_file.relative_to(REPO_ROOT)}:{lineno} imports '{pkg}'")
    assert web_import_violations == [], f"Forbidden LLM/ML/ONNX imports in apps/web-console: {web_import_violations}"

    # Verify uv.lock contains zero LLM SDKs anywhere and isolates ML/ONNX/HF packages strictly to eidos-factory-svc-embed.
    uv_lock = REPO_ROOT / "uv.lock"
    assert uv_lock.is_file(), "uv.lock must exist to verify transitive dependency policy"
    lock_data = tomllib.loads(uv_lock.read_text(encoding="utf-8"))
    locked_names = {
        _normalize_dep_name(str(pkg.get("name", ""))) for pkg in lock_data.get("package", []) if pkg.get("name")
    }
    assert locked_names, "uv.lock must list resolved packages"
    lock_llm_violations = sorted(locked_names & FORBIDDEN_LLM_PACKAGES)
    assert lock_llm_violations == [], f"Forbidden transitive LLM SDK packages in uv.lock: {lock_llm_violations}"
    lock_disallowed_ml = sorted((locked_names & FORBIDDEN_ML_ONNX_PACKAGES) - SVC_EMBED_ALLOWED_TRANSITIVE_ML_PACKAGES)
    assert lock_disallowed_ml == [], f"Disallowed ML/ONNX packages in uv.lock: {lock_disallowed_ml}"

    for non_embed_pkg in ("eidos-factory-core", "eidos-factory-api-index", "eidos-factory-worker-indexer"):
        closure = _transitive_lock_deps(lock_data, non_embed_pkg)
        leaked = sorted(closure & (FORBIDDEN_LLM_PACKAGES | FORBIDDEN_ML_ONNX_PACKAGES))
        assert leaked == [], f"ML/ONNX/LLM packages leaked into transitive closure of {non_embed_pkg}: {leaked}"

    svc_embed_closure = _transitive_lock_deps(lock_data, "eidos-factory-svc-embed")
    assert svc_embed_closure >= SVC_EMBED_ALLOWED_DIRECT_ML_PACKAGES, (
        f"apps/svc-embed must resolve direct ONNX runtime deps; closure missing {SVC_EMBED_ALLOWED_DIRECT_ML_PACKAGES - svc_embed_closure}"
    )
    assert sorted(svc_embed_closure & FORBIDDEN_LLM_PACKAGES) == []

    # Verify AST imports across packages/*/src and apps/*/src: zero LLM SDKs everywhere,
    # and onnxruntime/tokenizers strictly confined to apps/svc-embed/src/svc_embed/.
    source_roots = [
        *sorted((REPO_ROOT / "packages").glob("*/src/*")),
        *sorted((REPO_ROOT / "apps").glob("*/src/*")),
    ]
    source_roots = [
        p
        for p in source_roots
        if p.is_dir() and not p.name.endswith(".egg-info") and p.name != "__pycache__" and not p.name.startswith(".")
    ]
    assert len(source_roots) == 4, f"Expected 4 Python workspace source roots, got {source_roots}"
    svc_embed_src = (REPO_ROOT / "apps/svc-embed/src/svc_embed").resolve()
    py_files = [py_file for src_root in source_roots for py_file in sorted(src_root.rglob("*.py"))]
    assert py_files
    ast_violations: list[str] = []
    for py_file in py_files:
        allow_onnx = py_file.resolve().is_relative_to(svc_embed_src)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_forbidden_import(alias.name, allow_svc_embed_onnx=allow_onnx):
                        ast_violations.append(f"{py_file.relative_to(REPO_ROOT)}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if _is_forbidden_import(node.module, allow_svc_embed_onnx=allow_onnx):
                    ast_violations.append(f"{py_file.relative_to(REPO_ROOT)}: from {node.module} import ...")
                for alias in node.names:
                    combined = f"{node.module}.{alias.name}"
                    if _is_forbidden_import(combined, allow_svc_embed_onnx=allow_onnx):
                        ast_violations.append(
                            f"{py_file.relative_to(REPO_ROOT)}: from {node.module} import {alias.name}"
                        )
            elif isinstance(node, ast.Call) and node.args:
                func = node.func
                is_dynamic_import = (isinstance(func, ast.Name) and func.id in ("import_module", "__import__")) or (
                    isinstance(func, ast.Attribute) and func.attr == "import_module"
                )
                first_arg = node.args[0]
                if (
                    is_dynamic_import
                    and isinstance(first_arg, ast.Constant)
                    and isinstance(first_arg.value, str)
                    and _is_forbidden_import(first_arg.value, allow_svc_embed_onnx=allow_onnx)
                ):
                    ast_violations.append(f"{py_file.relative_to(REPO_ROOT)}: dynamic import {first_arg.value!r}")
    assert ast_violations == [], f"Forbidden LLM or unauthorized ML/ONNX imports in workspace source: {ast_violations}"

    # Guard helper behavior against PEP 508 URL refs, pnpm-lock keys, JS/TS imports, and ML/LLM module idioms.
    assert _normalize_dep_name("Google_GenAI @ https://example.com/pkg.whl") == "google-genai"
    assert _extract_pnpm_lock_package_name("@ai-sdk/openai@1.2.3(zod@3.24.0)") == "@ai-sdk/openai"
    assert _extract_pnpm_lock_package_name("onnxruntime-node@1.20.0") == "onnxruntime-node"
    assert _extract_pnpm_lock_package_name("openai@4.77.0") == "openai"
    sample_ts = """
        // import OpenAI from "openai";
        /* import "@huggingface/transformers"; */
        import OpenAI from "openai/resources/embeddings";
        export { pipeline } from "@huggingface/transformers";
        const ort = await import("onnxruntime-node");
        const local = require("./local-helper");
        const sdk = require("@ai-sdk/anthropic");
    """
    assert [pkg for _, pkg in _iter_js_ts_imported_packages(sample_ts)] == [
        "openai",
        "@huggingface/transformers",
        "onnxruntime-node",
        "@ai-sdk/anthropic",
    ]
    assert _is_forbidden_import("google.genai")
    assert _is_forbidden_import("google.cloud.aiplatform")
    assert _is_forbidden_import("onnxruntime.capi", allow_svc_embed_onnx=False)
    assert not _is_forbidden_import("onnxruntime.capi", allow_svc_embed_onnx=True)
    assert _is_forbidden_import("numpy", allow_svc_embed_onnx=False)
    assert not _is_forbidden_import("numpy", allow_svc_embed_onnx=True)
    assert _is_forbidden_import("huggingface_hub", allow_svc_embed_onnx=True)
    assert _is_forbidden_import("openai", allow_svc_embed_onnx=True)

    # Verify retired wrapper CLI libs (typer/rich) are absent from workspace manifests & uv.lock,
    # and DB dependencies stay isolated under eidos-factory-core[db] (never installed by svc-embed).
    retired_cli_libs = {"typer", "rich"}
    assert sorted(all_manifest_deps & retired_cli_libs) == [], (
        f"Unexpected CLI deps in manifests: {all_manifest_deps & retired_cli_libs}"
    )
    assert sorted(locked_names & retired_cli_libs) == [], (
        f"Unexpected CLI deps in uv.lock: {locked_names & retired_cli_libs}"
    )

    core_data = tomllib.loads((REPO_ROOT / "packages/factory-core/pyproject.toml").read_text(encoding="utf-8"))
    core_project = core_data.get("project", {})
    assert "scripts" not in core_project, "packages/factory-core must not define console scripts"
    db_pkgs = {"alembic", "sqlalchemy", "sqlmodel", "psycopg"}
    core_base_deps = {_normalize_dep_name(d) for d in core_project.get("dependencies", [])}
    assert sorted(core_base_deps & db_pkgs) == [], (
        f"DB deps leaked into factory-core base deps: {core_base_deps & db_pkgs}"
    )
    core_db_extra = {_normalize_dep_name(d) for d in core_project.get("optional-dependencies", {}).get("db", [])}
    assert db_pkgs <= core_db_extra, f"factory-core[db] extra missing DB packages: {db_pkgs - core_db_extra}"

    for db_app in ("apps/api-index/pyproject.toml", "apps/worker-indexer/pyproject.toml"):
        raw_deps = [
            re.sub(r"\s+", "", dep.lower())
            for dep in tomllib.loads((REPO_ROOT / db_app).read_text(encoding="utf-8"))
            .get("project", {})
            .get("dependencies", [])
        ]
        assert any(dep.startswith("eidos-factory-core[db]") for dep in raw_deps), (
            f"{db_app} must depend on eidos-factory-core[db]"
        )

    embed_raw_deps = [
        re.sub(r"\s+", "", dep.lower())
        for dep in tomllib.loads((REPO_ROOT / "apps/svc-embed/pyproject.toml").read_text(encoding="utf-8"))
        .get("project", {})
        .get("dependencies", [])
    ]
    assert any(dep == "eidos-factory-core" for dep in embed_raw_deps), (
        "apps/svc-embed/pyproject.toml must depend on plain eidos-factory-core (without [db])"
    )
    assert all("[db]" not in dep for dep in embed_raw_deps), "apps/svc-embed must never depend on [db] extra"
    embed_norm_deps = {_normalize_dep_name(d) for d in embed_raw_deps}
    assert sorted(embed_norm_deps & db_pkgs) == [], (
        f"apps/svc-embed must not depend on DB packages: {embed_norm_deps & db_pkgs}"
    )
    assert sorted(svc_embed_closure & db_pkgs) == [], (
        f"apps/svc-embed transitive closure must not contain DB packages: {svc_embed_closure & db_pkgs}"
    )
