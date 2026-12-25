"""Duplicate-key-rejecting YAML 1.2.2 loader backed by fastyaml-rs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import fast_yaml

from eidos_factory.config.schema import FactoryConfig

_MAX_YAML_BYTES = 2 * 1024 * 1024
_MAX_YAML_DEPTH = 32
_MAX_YAML_NODES = 20_000
_MAX_YAML_STRING_BYTES = 4 * 1024 * 1024
_MERGE_KEY_RE = re.compile(r"(?:^|[\s,{?])<<\s*:", re.MULTILINE)
_BLOCK_HEADER_RE = re.compile(r"^[|>](?:[+-][1-9]?|[1-9][+-]?)?[ \t]*(?:#.*)?$")
_FLOW_OR_WS = frozenset(" \t\n\r,[]{}")
_FLOW_COLON_FOLLOW = frozenset(" \t,[]{}")


class FactoryConfigError(ValueError):
    """Raised when factory.yaml cannot be parsed or fails validation."""


def _translate_fast_yaml_error(exc: Exception, *, root_label: str) -> FactoryConfigError:
    """Translate fast_yaml Rust parser/linter exceptions into descriptive FactoryConfigError messages."""
    message = str(exc)
    lower = message.lower()
    if "alias expansion exceeds" in lower:
        return FactoryConfigError(f"{root_label} must not use YAML anchors/aliases.")
    if "document count exceeds" in lower:
        return FactoryConfigError(f"{root_label} must contain a single YAML document.")
    if "nesting depth exceeds" in lower:
        return FactoryConfigError(f"{root_label} exceeds maximum YAML nesting depth ({_MAX_YAML_DEPTH}).")
    if "complex keys" in lower:
        return FactoryConfigError(f"Unsupported non-scalar YAML key: {message}")
    return FactoryConfigError(f"Invalid YAML syntax: {message}")


def _scan_yaml_structure(text: str, *, root_label: str) -> str:
    """Mask quoted scalars, block scalars, and comments while rejecting inline merge keys and anchors at node start."""
    lines = text.split("\n")
    out_lines: list[str] = []
    in_single = False
    in_double = False
    in_block = False
    block_parent_indent = -1
    block_content_indent: int | None = None
    plain_scalar_parent_indent: int | None = None
    pending_block_parent_indent: int | None = None
    flow_depth = 0
    at_node_start = True

    for raw_line in lines:
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        if in_block:
            stripped = line.lstrip(" ")
            if not stripped:
                out_lines.append("")
                continue
            indent = len(line) - len(stripped)
            if block_content_indent is None:
                if indent > block_parent_indent:
                    block_content_indent = indent
                    out_lines.append("")
                    continue
                in_block = False
                block_parent_indent = -1
                block_content_indent = None
            elif indent >= block_content_indent:
                out_lines.append("")
                continue
            else:
                in_block = False
                block_parent_indent = -1
                block_content_indent = None

        stripped_line = line.lstrip(" ")
        if not stripped_line:
            out_lines.append("")
            continue

        out: list[str] = []
        i = 0
        n = len(line)
        line_indent = n - len(stripped_line)

        continuing_plain = False
        inherited_parent_indent: int | None = None
        if flow_depth == 0 and not in_single and not in_double:
            continuing_plain = plain_scalar_parent_indent is not None and line_indent > plain_scalar_parent_indent
            if not continuing_plain:
                plain_scalar_parent_indent = None
                if pending_block_parent_indent is not None and line_indent > pending_block_parent_indent:
                    inherited_parent_indent = pending_block_parent_indent
                pending_block_parent_indent = None
            at_node_start = not continuing_plain

        content_indent = line_indent
        saw_content = False
        saw_mapping_colon = False
        saw_block_indicator = False
        ended_in_plain_scalar = continuing_plain
        just_closed_delim = False

        while i < n:
            ch = line[i]
            nxt = line[i + 1] if i + 1 < n else ""
            if in_single:
                if ch == "'" and nxt == "'":
                    i += 2
                    continue
                if ch == "'":
                    in_single = False
                    just_closed_delim = True
                i += 1
                continue
            if in_double:
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == '"':
                    in_double = False
                    just_closed_delim = True
                i += 1
                continue

            if ch == "#" and (i == 0 or line[i - 1] in (" ", "\t")):
                break

            if ch in (" ", "\t"):
                out.append(ch)
                i += 1
                continue

            if at_node_start:
                if ch in ("-", "?") and (nxt == "" or nxt in (" ", "\t")) and flow_depth == 0:
                    saw_block_indicator = True
                    out.append(ch)
                    i += 1
                    continue
                if ch in ("|", ">") and flow_depth == 0:
                    rest = line[i:]
                    if _BLOCK_HEADER_RE.match(rest):
                        in_block = True
                        block_parent_indent = content_indent if saw_content else line_indent
                        explicit = [c for c in rest[1:3] if "1" <= c <= "9"]
                        block_content_indent = (block_parent_indent + int(explicit[0])) if explicit else None
                        plain_scalar_parent_indent = None
                        pending_block_parent_indent = None
                        ended_in_plain_scalar = False
                        break
                if not saw_content:
                    content_indent = i
                    saw_content = True
                if ch in ("'", '"'):
                    if ch == "'":
                        in_single = True
                    else:
                        in_double = True
                    at_node_start = False
                    ended_in_plain_scalar = False
                    just_closed_delim = False
                    out.append(" ")
                    i += 1
                    continue
                if ch == "&" and nxt and nxt not in _FLOW_OR_WS:
                    raise FactoryConfigError(f"{root_label} must not use YAML anchors/aliases.")
                if ch == "!":
                    # Consume YAML tag (!tag / !!str / !<uri>) and keep at_node_start for the tagged node.
                    j = i + 1
                    while j < n and line[j] not in (" ", "\t", ",", "[", "]", "{", "}"):
                        j += 1
                    out.append(" ")
                    i = j
                    continue

            if not saw_content:
                content_indent = i
                saw_content = True

            if ch in ("[", "{") and (at_node_start or flow_depth > 0):
                flow_depth += 1
                at_node_start = True
                ended_in_plain_scalar = False
                just_closed_delim = False
                out.append(ch)
                i += 1
                continue
            if ch in ("]", "}") and flow_depth > 0:
                flow_depth -= 1
                at_node_start = False
                ended_in_plain_scalar = False
                just_closed_delim = True
                out.append(ch)
                i += 1
                continue
            if ch == "," and flow_depth > 0:
                at_node_start = True
                ended_in_plain_scalar = False
                just_closed_delim = False
                out.append(ch)
                i += 1
                continue
            is_mapping_colon = ch == ":" and (
                nxt == "" or nxt in (" ", "\t") or (flow_depth > 0 and (nxt in _FLOW_COLON_FOLLOW or just_closed_delim))
            )
            if is_mapping_colon:
                if flow_depth == 0:
                    saw_mapping_colon = True
                at_node_start = True
                ended_in_plain_scalar = False
                just_closed_delim = False
                out.append(ch)
                i += 1
                continue

            at_node_start = False
            ended_in_plain_scalar = True
            just_closed_delim = False
            out.append(ch)
            i += 1

        if not in_block and not in_single and not in_double and flow_depth == 0:
            if ended_in_plain_scalar and not continuing_plain:
                if saw_mapping_colon:
                    plain_scalar_parent_indent = content_indent
                elif saw_block_indicator:
                    plain_scalar_parent_indent = line_indent
                elif inherited_parent_indent is not None:
                    plain_scalar_parent_indent = inherited_parent_indent
                else:
                    plain_scalar_parent_indent = content_indent
            elif at_node_start and (saw_mapping_colon or saw_block_indicator):
                plain_scalar_parent_indent = None
                pending_block_parent_indent = content_indent if saw_mapping_colon else line_indent
            elif not ended_in_plain_scalar:
                plain_scalar_parent_indent = None
                pending_block_parent_indent = None
        out_lines.append("".join(out))

    if in_single or in_double:
        raise FactoryConfigError(f"Invalid YAML syntax: unclosed quoted scalar in {root_label}.")
    return "\n".join(out_lines)


def _validate_yaml_tree_bounds(value: Any, *, root_label: str) -> None:
    """Enforce recursion depth, node budget, string byte budget, and zero shared alias container references."""
    seen_containers: set[int] = set()
    visited = 0
    total_string_bytes = 0

    def _walk(node: Any, depth: int) -> None:
        nonlocal visited, total_string_bytes
        visited += 1
        if visited > _MAX_YAML_NODES:
            raise FactoryConfigError(f"{root_label} exceeds maximum YAML node budget ({_MAX_YAML_NODES}).")
        if depth > _MAX_YAML_DEPTH:
            raise FactoryConfigError(f"{root_label} exceeds maximum YAML nesting depth ({_MAX_YAML_DEPTH}).")
        if isinstance(node, str):
            total_string_bytes += len(node.encode("utf-8"))
            if total_string_bytes > _MAX_YAML_STRING_BYTES:
                raise FactoryConfigError(
                    f"{root_label} exceeds maximum decoded string budget ({_MAX_YAML_STRING_BYTES} bytes)."
                )
        elif isinstance(node, dict):
            obj_id = id(node)
            if obj_id in seen_containers:
                raise FactoryConfigError(f"{root_label} must not use YAML anchors/aliases on mappings.")
            seen_containers.add(obj_id)
            for k, v in node.items():
                if k == "<<":
                    raise FactoryConfigError(f"{root_label} must not use YAML '<<' merge keys.")
                if isinstance(k, str):
                    total_string_bytes += len(k.encode("utf-8"))
                    if total_string_bytes > _MAX_YAML_STRING_BYTES:
                        raise FactoryConfigError(
                            f"{root_label} exceeds maximum decoded string budget ({_MAX_YAML_STRING_BYTES} bytes)."
                        )
                _walk(v, depth + 1)
        elif isinstance(node, list):
            obj_id = id(node)
            if obj_id in seen_containers:
                raise FactoryConfigError(f"{root_label} must not use YAML anchors/aliases on sequences.")
            seen_containers.add(obj_id)
            for item in node:
                _walk(item, depth + 1)

    _walk(value, 0)


def load_unique_yaml_mapping(text: str, *, root_label: str = "YAML document") -> dict[str, Any]:
    """Parse raw YAML text strictly (YAML 1.2.2), rejecting duplicate keys, aliases, merge keys, and multi-doc streams."""
    raw_bytes = len(text.encode("utf-8"))
    if raw_bytes > _MAX_YAML_BYTES:
        raise FactoryConfigError(f"{root_label} exceeds maximum size of {_MAX_YAML_BYTES} bytes.")

    unquoted = _scan_yaml_structure(text, root_label=root_label)
    if _MERGE_KEY_RE.search(unquoted):
        raise FactoryConfigError(f"{root_label} must not use YAML '<<' merge keys.")

    lint_cfg = (
        fast_yaml.lint.LintConfig()
        .with_max_input_bytes(_MAX_YAML_BYTES)
        .with_max_depth(_MAX_YAML_DEPTH)
        .with_max_alias_bytes(1)
        .with_max_documents(1)
    )
    try:
        diagnostics = fast_yaml.lint.Linter(lint_cfg).lint(text)
    except (fast_yaml.YAMLError, ValueError) as exc:
        raise _translate_fast_yaml_error(exc, root_label=root_label) from exc

    for diag in diagnostics:
        if diag.code == "duplicate-key":
            detail = diag.message.removeprefix("duplicate key ")
            raise FactoryConfigError(f"Duplicate YAML key {detail}")

    try:
        raw_docs = list(
            fast_yaml.safe_load_all(
                text,
                max_depth=_MAX_YAML_DEPTH,
                max_alias_bytes=1,
                max_documents=1,
            )
        )
    except (fast_yaml.YAMLError, ValueError) as exc:
        raise _translate_fast_yaml_error(exc, root_label=root_label) from exc

    if len(raw_docs) > 1:
        raise FactoryConfigError(f"{root_label} must contain a single YAML document.")
    raw = raw_docs[0] if raw_docs else None
    if not isinstance(raw, dict):
        raise FactoryConfigError(f"{root_label} root must be a YAML mapping.")
    _validate_yaml_tree_bounds(raw, root_label=root_label)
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
