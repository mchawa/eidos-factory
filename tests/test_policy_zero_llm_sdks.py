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
        "google-generativeai",
        "google-genai",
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
        "langgraph",
        "litellm",
        "llama-index",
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
    """Verify INV-POL-ZERO-LLM-SDKS across pyproject.toml (deps, optional, groups), uv.lock, and src/ AST imports."""
    pyproject = REPO_ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))

    deps: list[str] = list(data.get("project", {}).get("dependencies", []))
    for opt_deps in data.get("project", {}).get("optional-dependencies", {}).values():
        deps.extend(opt_deps)
    for group_deps in data.get("dependency-groups", {}).values():
        deps.extend(group_deps)

    normalized = {_normalize_dep_name(dep) for dep in deps}
    pyproject_violations = sorted(normalized & FORBIDDEN_LLM_PACKAGES)
    assert pyproject_violations == [], f"Forbidden LLM SDK dependencies in pyproject.toml: {pyproject_violations}"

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

    # Verify every Python module under src/eidos_factory/ has zero AST imports of LLM SDKs.
    src_dir = REPO_ROOT / "src" / "eidos_factory"
    py_files = sorted(src_dir.rglob("*.py"))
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
