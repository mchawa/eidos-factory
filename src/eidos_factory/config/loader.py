"""Duplicate-key-rejecting YAML 1.2.2 loader backed by fastyaml-rs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import fast_yaml

from eidos_factory.config.schema import FactoryConfig


class FactoryConfigError(ValueError):
    """Raised when factory.yaml cannot be parsed or fails validation."""


def load_unique_yaml_mapping(text: str, *, root_label: str = "YAML document") -> dict[str, Any]:
    """Parse raw YAML text strictly (YAML 1.2.2), rejecting duplicate keys and non-mapping roots."""
    try:
        diagnostics = fast_yaml.lint.lint(text)
    except (fast_yaml.YAMLError, ValueError) as exc:
        raise FactoryConfigError(f"Invalid YAML syntax: {exc}") from exc

    for diag in diagnostics:
        if diag.code == "duplicate-key":
            detail = diag.message.removeprefix("duplicate key ")
            raise FactoryConfigError(f"Duplicate YAML key {detail}")

    try:
        docs = [doc for doc in fast_yaml.safe_load_all(text) if doc is not None]
    except (fast_yaml.YAMLError, ValueError) as exc:
        message = str(exc)
        if "complex keys" in message.lower():
            raise FactoryConfigError(f"Unsupported non-scalar YAML key: {message}") from exc
        raise FactoryConfigError(f"Invalid YAML syntax: {message}") from exc

    if len(docs) > 1:
        raise FactoryConfigError(f"{root_label} must contain a single YAML document.")
    raw = docs[0] if docs else None
    if not isinstance(raw, dict):
        raise FactoryConfigError(f"{root_label} root must be a YAML mapping.")
    result: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise FactoryConfigError(f"{root_label} top-level keys must be strings, got {type(key).__name__}.")
        result[key] = value
    return result


def parse_factory_yaml(text: str) -> FactoryConfig:
    """Parse raw YAML text strictly (rejecting duplicate keys) into a FactoryConfig."""
    raw = load_unique_yaml_mapping(text, root_label="factory.yaml")
    try:
        return FactoryConfig.model_validate(raw)
    except Exception as exc:
        raise FactoryConfigError(str(exc)) from exc


def load_factory_config(path: str | Path = "factory.yaml") -> FactoryConfig:
    """Load and validate a factory.yaml file from disk."""
    config_path = Path(path)
    if not config_path.is_file():
        raise FactoryConfigError(f"Configuration file not found: {config_path}")
    try:
        text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise FactoryConfigError(f"Could not read configuration file '{config_path}': {exc}") from exc
    return parse_factory_yaml(text)
