"""Duplicate-key-rejecting YAML loader for factory.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from eidos_factory.config.schema import FactoryConfig


class FactoryConfigError(ValueError):
    """Raised when factory.yaml cannot be parsed or fails validation."""


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML SafeLoader subclass that fails closed on duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, (str, int, float, bool, type(None))):
            raise FactoryConfigError(f"Unsupported non-scalar YAML key at line {key_node.start_mark.line + 1}.")
        if key in mapping:
            raise FactoryConfigError(f"Duplicate YAML key '{key}' at line {key_node.start_mark.line + 1}.")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def load_unique_yaml_mapping(text: str, *, root_label: str = "YAML document") -> dict[str, Any]:
    """Parse raw YAML text strictly, rejecting duplicate mapping keys and non-mapping roots."""
    try:
        raw = yaml.load(text, Loader=_UniqueKeySafeLoader)  # noqa: S506
    except yaml.YAMLError as exc:
        raise FactoryConfigError(f"Invalid YAML syntax: {exc}") from exc
    if not isinstance(raw, dict):
        raise FactoryConfigError(f"{root_label} root must be a YAML mapping.")
    return raw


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
