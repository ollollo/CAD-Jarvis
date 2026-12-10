"""Minimal, pure-stdlib YAML serializer, frontmatter renderer, and structural validator."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

_YAML_BOOL_OR_NULL = {
    "true",
    "false",
    "yes",
    "no",
    "on",
    "off",
    "null",
    "~",
    "y",
    "n",
}
_YAML_NUMBER_RE = re.compile(r"^[+-]?(?:0x[0-9a-fA-F]+|0o[0-7]+|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)$")
_YAML_SPECIAL_CHARS = set(":#{}[],&*?|-<>=!%@`'\"\n\r\t")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _quote_string(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _needs_quoting(value: str) -> bool:
    if value == "":
        return True
    if value != value.strip():
        return True
    if value.lower() in _YAML_BOOL_OR_NULL:
        return True
    if _YAML_NUMBER_RE.match(value):
        return True
    return any(ch in _YAML_SPECIAL_CHARS for ch in value)


def format_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return ".nan"
        if math.isinf(value):
            return ".inf" if value > 0 else "-.inf"
        return repr(value)
    if isinstance(value, str):
        return _quote_string(value) if _needs_quoting(value) else value
    raise TypeError(f"Unsupported YAML scalar type: {type(value).__name__}")


def format_key(key: str) -> str:
    if not isinstance(key, str):
        raise TypeError(f"YAML keys must be str, got {type(key).__name__}")
    if _SAFE_KEY_RE.match(key) and key.lower() not in _YAML_BOOL_OR_NULL:
        return key
    return _quote_string(key)


def _dump_node(value: Any, indent: int) -> list[str]:
    pad = " " * indent
    if isinstance(value, Mapping):
        if not value:
            return [f"{pad}{{}}"]
        lines: list[str] = []
        for key, item in value.items():
            k = format_key(key)
            if isinstance(item, Mapping):
                if not item:
                    lines.append(f"{pad}{k}: {{}}")
                else:
                    lines.append(f"{pad}{k}:")
                    lines.extend(_dump_node(item, indent + 2))
            elif isinstance(item, (list, tuple)):
                if not item:
                    lines.append(f"{pad}{k}: []")
                else:
                    lines.append(f"{pad}{k}:")
                    lines.extend(_dump_node(item, indent + 2))
            else:
                lines.append(f"{pad}{k}: {format_scalar(item)}")
        return lines

    if isinstance(value, (list, tuple)):
        if not value:
            return [f"{pad}[]"]
        lines = []
        for item in value:
            if isinstance(item, Mapping):
                if not item:
                    lines.append(f"{pad}- {{}}")
                else:
                    sub = _dump_node(item, indent + 2)
                    first = sub[0].lstrip()
                    lines.append(f"{pad}- {first}")
                    lines.extend(sub[1:])
            elif isinstance(item, (list, tuple)):
                if not item:
                    lines.append(f"{pad}- []")
                else:
                    lines.append(f"{pad}-")
                    lines.extend(_dump_node(item, indent + 2))
            else:
                lines.append(f"{pad}- {format_scalar(item)}")
        return lines

    return [f"{pad}{format_scalar(value)}"]


def dumps(data: Any) -> str:
    """Serialize a Python data structure to clean block-style YAML."""
    return "\n".join(_dump_node(data, 0)).rstrip() + "\n"


def render_frontmatter(meta: Mapping[str, Any], body: str) -> str:
    """Render a Markdown document prefixed by YAML frontmatter."""
    fm = dumps(meta).rstrip("\n")
    clean_body = body.lstrip("\n")
    return f"---\n{fm}\n---\n\n{clean_body}"


def _unquote_scalar(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        inner = val[1:-1]
        return (
            inner.replace('\\"', '"')
            .replace("\\n", "\n")
            .replace("\\r", "\r")
            .replace("\\t", "\t")
            .replace("\\\\", "\\")
        )
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1].replace("''", "'")
    return val


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse leading YAML frontmatter (`--- ... ---`) into a flat dict and body."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise ValueError("Missing opening YAML frontmatter delimiter '---'")
    lines = normalized.split("\n")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError("Missing closing YAML frontmatter delimiter '---'")

    meta: dict[str, str] = {}
    for raw_line in lines[1:end_idx]:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in raw_line:
            raise ValueError(f"Invalid frontmatter line (missing ':'): {raw_line!r}")
        key, raw_val = raw_line.split(":", 1)
        clean_key = _unquote_scalar(key.strip())
        if not clean_key:
            raise ValueError(f"Empty frontmatter key in line: {raw_line!r}")
        meta[clean_key] = _unquote_scalar(raw_val)

    body = "\n".join(lines[end_idx + 1 :])
    return meta, body


def validate_yaml_subset(text: str) -> list[str]:
    """Validate structural integrity of YAML emitted by this module (stdlib-only)."""
    errors: list[str] = []
    lines = text.replace("\r\n", "\n").splitlines()
    if not lines:
        return ["YAML document is empty"]

    for lineno, line in enumerate(lines, start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        leading = len(line) - len(line.lstrip(" "))
        if "\t" in line[:leading]:
            errors.append(f"Line {lineno}: tabs are forbidden in YAML indentation")
        if leading % 2 != 0:
            errors.append(f"Line {lineno}: indentation must be a multiple of 2 spaces")
        stripped = line.lstrip(" ")
        if stripped.startswith("- ") or stripped == "-":
            payload = stripped[2:] if stripped.startswith("- ") else ""
            if payload and payload[0] == '"' and not payload.endswith('"'):
                errors.append(f"Line {lineno}: unterminated quoted string")
            continue
        if ":" not in stripped:
            errors.append(f"Line {lineno}: expected mapping entry 'key: value', got {stripped!r}")
            continue
        _, val = stripped.split(":", 1)
        val = val.strip()
        if val.startswith('"') and (len(val) < 2 or not val.endswith('"')):
            errors.append(f"Line {lineno}: unterminated double-quoted string")
    return errors
