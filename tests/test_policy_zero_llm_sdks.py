"""Tests enforcing POL-ZERO-LLM-SDKS across pyproject.toml, uv.lock, and src/ AST imports."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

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
        "transformers",
        "huggingface-hub",
        "ai",
        "@ai-sdk/openai",
        "@ai-sdk/anthropic",
        "@ai-sdk/google",
    }
)

FORBIDDEN_IMPORT_PREFIXES: tuple[str, ...] = (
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
    "transformers",
    "huggingface_hub",
)


def _normalize_dep_name(dep: str) -> str:
    name = dep.split(";")[0].split("@")[0].split("[")[0]
    for op in ("==", ">=", "<=", "~=", "!=", ">", "<"):
        name = name.split(op)[0]
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _is_forbidden_import(module_name: str) -> bool:
    lowered = module_name.strip().lower()
    return any(lowered == prefix or lowered.startswith(f"{prefix}.") for prefix in FORBIDDEN_IMPORT_PREFIXES)


@pytest.mark.invariant
def test_pyproject_contains_zero_llm_sdk_dependencies() -> None:
    """Verify INV-POL-ZERO-LLM-SDKS across all workspace pyproject.toml files, console package.json, uv.lock, and AST imports."""
    import orjson

    pyprojects = [
        REPO_ROOT / "pyproject.toml",
        *sorted((REPO_ROOT / "packages").glob("*/pyproject.toml")),
        *sorted((REPO_ROOT / "apps").glob("*/pyproject.toml")),
    ]
    assert len(pyprojects) >= 6, f"Expected root + 5 Python workspace manifests, found {pyprojects}"

    deps: list[str] = []
    for pyproject in pyprojects:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        project = data.get("project", {})
        deps.extend(project.get("dependencies", []))
        for opt_deps in project.get("optional-dependencies", {}).values():
            deps.extend(opt_deps)
        for group_deps in data.get("dependency-groups", {}).values():
            deps.extend(group_deps)

    normalized = {_normalize_dep_name(dep) for dep in deps}

    console_pkg = REPO_ROOT / "apps/console/package.json"
    pkg_json = orjson.loads(console_pkg.read_bytes())
    for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        for pkg_name in pkg_json.get(section, {}):
            normalized.add(str(pkg_name).strip().lower().replace("_", "-"))

    pyproject_violations = sorted(normalized & FORBIDDEN_LLM_PACKAGES)
    assert pyproject_violations == [], f"Forbidden LLM SDK dependencies in workspace manifests: {pyproject_violations}"

    # Verify transitive dependency graph in uv.lock contains zero LLM SDK packages.
    uv_lock = REPO_ROOT / "uv.lock"
    assert uv_lock.is_file(), "uv.lock must exist to verify transitive dependency policy"
    lock_data = tomllib.loads(uv_lock.read_text(encoding="utf-8"))
    locked_names = {
        _normalize_dep_name(str(pkg.get("name", ""))) for pkg in lock_data.get("package", []) if pkg.get("name")
    }
    assert locked_names, "uv.lock must list resolved packages"
    lock_violations = sorted(locked_names & FORBIDDEN_LLM_PACKAGES)
    assert lock_violations == [], f"Forbidden transitive LLM SDK packages in uv.lock: {lock_violations}"

    # Verify every Python module under packages/*/src and apps/*/src has zero AST imports of LLM SDKs.
    source_roots = [
        *sorted((REPO_ROOT / "packages").glob("*/src/*")),
        *sorted((REPO_ROOT / "apps").glob("*/src/*")),
    ]
    source_roots = [
        p
        for p in source_roots
        if p.is_dir() and not p.name.endswith(".egg-info") and p.name != "__pycache__" and not p.name.startswith(".")
    ]
    assert len(source_roots) == 5, f"Expected 5 Python workspace source roots, got {source_roots}"
    py_files = [py_file for src_root in source_roots for py_file in sorted(src_root.rglob("*.py"))]
    assert py_files
    ast_violations: list[str] = []
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_forbidden_import(alias.name):
                        ast_violations.append(f"{py_file.relative_to(REPO_ROOT)}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if _is_forbidden_import(node.module):
                    ast_violations.append(f"{py_file.relative_to(REPO_ROOT)}: from {node.module} import ...")
                for alias in node.names:
                    combined = f"{node.module}.{alias.name}"
                    if _is_forbidden_import(combined):
                        ast_violations.append(
                            f"{py_file.relative_to(REPO_ROOT)}: from {node.module} import {alias.name}"
                        )
    assert ast_violations == [], f"Forbidden LLM SDK imports in control plane: {ast_violations}"
    # Guard helper behavior against PEP 508 URL refs and `from google import genai` idioms.
    assert _normalize_dep_name("Google_GenAI @ https://example.com/pkg.whl") == "google-genai"
    assert _is_forbidden_import("google.genai")
    assert _is_forbidden_import("google.cloud.aiplatform")
