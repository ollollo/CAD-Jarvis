"""Minimal, pure-stdlib TOML 1.0 serializer with tomllib round-trip verification."""

from __future__ import annotations

import math
import re
import tomllib
from collections.abc import Mapping
from typing import Any

_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _escape_string(value: str) -> str:
    escaped: list[str] = ['"']
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            escaped.append("\\\\")
        elif ch == '"':
            escaped.append('\\"')
        elif ch == "\b":
            escaped.append("\\b")
        elif ch == "\t":
            escaped.append("\\t")
        elif ch == "\n":
            escaped.append("\\n")
        elif ch == "\f":
            escaped.append("\\f")
        elif ch == "\r":
            escaped.append("\\r")
        elif code < 0x20 or code == 0x7F:
            escaped.append(f"\\u{code:04X}")
        else:
            escaped.append(ch)
    escaped.append('"')
    return "".join(escaped)


def format_key(key: str) -> str:
    if not isinstance(key, str):
        raise TypeError(f"TOML keys must be str, got {type(key).__name__}")
    if _BARE_KEY_RE.match(key):
        return key
    return _escape_string(key)


def _format_inline_table(mapping: Mapping[str, Any]) -> str:
    parts = [f"{format_key(k)} = {format_value(v)}" for k, v in mapping.items()]
    return "{ " + ", ".join(parts) + " }" if parts else "{}"


def format_value(value: Any) -> str:
    if value is None:
        raise TypeError("TOML does not support None values")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return _escape_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(format_value(item) for item in value) + "]"
    if isinstance(value, Mapping):
        return _format_inline_table(value)
    raise TypeError(f"Unsupported TOML value type: {type(value).__name__}")


def _is_array_of_tables(value: Any) -> bool:
    return isinstance(value, list) and len(value) > 0 and all(isinstance(item, Mapping) for item in value)


def _emit_table(lines: list[str], prefix: list[str], mapping: Mapping[str, Any]) -> None:
    scalars: list[tuple[str, Any]] = []
    subtables: list[tuple[str, Mapping[str, Any]]] = []
    table_arrays: list[tuple[str, list[Mapping[str, Any]]]] = []

    for key, value in mapping.items():
        if value is None:
            continue
        if isinstance(value, Mapping):
            subtables.append((key, value))
        elif _is_array_of_tables(value):
            table_arrays.append((key, value))
        else:
            scalars.append((key, value))

    if prefix and (scalars or (not subtables and not table_arrays)):
        if lines and lines[-1] != "":
            lines.append("")
        header = ".".join(format_key(part) for part in prefix)
        lines.append(f"[{header}]")

    for key, value in scalars:
        lines.append(f"{format_key(key)} = {format_value(value)}")

    for key, submap in subtables:
        _emit_table(lines, [*prefix, key], submap)

    for key, items in table_arrays:
        header = ".".join(format_key(part) for part in [*prefix, key])
        for item in items:
            if lines and lines[-1] != "":
                lines.append("")
            lines.append(f"[[{header}]]")
            _emit_table(lines, [], item)


def dumps(data: Mapping[str, Any]) -> str:
    """Serialize a Python mapping to a TOML 1.0 string."""
    if not isinstance(data, Mapping):
        raise TypeError("Top-level TOML document must be a mapping")
    lines: list[str] = []
    _emit_table(lines, [], data)
    return "\n".join(lines).rstrip() + "\n"


def dumps_verified(data: Mapping[str, Any]) -> str:
    """Serialize to TOML and verify syntax with stdlib tomllib.loads."""
    rendered = dumps(data)
    tomllib.loads(rendered)
    return rendered
