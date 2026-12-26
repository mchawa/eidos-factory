"""HarnessAdapter registry for supported ACP-only coding-agent harnesses."""

from __future__ import annotations

from factory_core.adapters.base import HarnessAdapter
from factory_core.adapters.goose import GooseAdapter
from factory_core.adapters.opencode import OpenCodeAdapter

_HARNESS_NAMES: tuple[str, ...] = ("goose", "opencode")


def list_harness_names() -> tuple[str, ...]:
    """Return supported ACP harness identifiers."""
    return _HARNESS_NAMES


def get_harness_adapter(name: str, *, binary: str | None = None) -> HarnessAdapter:
    """Instantiate a HarnessAdapter by canonical name ('goose' or 'opencode')."""
    normalized = name.strip().lower()
    if normalized == "goose":
        return GooseAdapter(binary=binary or "goose")
    if normalized == "opencode":
        return OpenCodeAdapter(binary=binary or "opencode")
    raise ValueError(f"Unsupported harness '{name}'. Supported harnesses: {', '.join(_HARNESS_NAMES)}.")
