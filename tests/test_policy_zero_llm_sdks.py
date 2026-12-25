"""Tests enforcing POL-ZERO-LLM-SDKS."""

from __future__ import annotations

import tomllib
from pathlib import Path

FORBIDDEN_LLM_PACKAGES = {
    "openai",
    "anthropic",
    "google-generativeai",
    "google-genai",
    "langchain",
    "langchain-core",
    "litellm",
    "llama-index",
    "crewai",
    "autogen",
}


def test_pyproject_contains_zero_llm_sdk_dependencies() -> None:
    """Verify INV-POL-ZERO-LLM-SDKS: orchestrator dependencies exclude LLM SDKs."""
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps: list[str] = list(data.get("project", {}).get("dependencies", []))
    for group_deps in data.get("dependency-groups", {}).values():
        deps.extend(group_deps)

    normalized = set()
    for dep in deps:
        name = dep.split(";")[0].split("[")[0]
        for op in ("==", ">=", "<=", "~=", "!=", ">", "<"):
            name = name.split(op)[0]
        normalized.add(name.strip().lower().replace("_", "-"))

    violations = sorted(normalized & FORBIDDEN_LLM_PACKAGES)
    assert violations == [], f"Forbidden LLM SDK dependencies found: {violations}"
