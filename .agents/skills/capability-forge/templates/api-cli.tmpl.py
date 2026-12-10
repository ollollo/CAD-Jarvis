#!/usr/bin/env python3
"""Template for a zero-dependency Code Mode CLI utility with mandatory `--describe`."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

TOOL_CONTRACT: dict[str, Any] = {
    "name": "{{TOOL_NAME}}",
    "version": "1.0.0",
    "description": "{{TOOL_DESCRIPTION}}",
    "env_refs": ["{{API_KEY_ENV_VAR}}"],
    "arguments": [
        {
            "name": "--describe",
            "type": "boolean",
            "required": False,
            "description": "Print this compact JSON contract and exit.",
        },
        {
            "name": "--query",
            "type": "string",
            "required": False,
            "description": "Primary input parameter for the tool.",
        },
    ],
    "returns": {
        "type": "object",
        "fields": ["ok", "data"],
    },
    "examples": [
        "python .agents/tools/{{TOOL_FILENAME}} --describe",
        "python .agents/tools/{{TOOL_FILENAME}} --query sample",
    ],
}


def run_tool(query: str) -> dict[str, Any]:
    api_key = os.environ.get("{{API_KEY_ENV_VAR}}", "")
    if not api_key:
        raise RuntimeError("Missing required environment variable: {{API_KEY_ENV_VAR}}")

    # Replace with real stdlib urllib.request call or local computation.
    _ = urllib.request, urllib.error
    return {"ok": True, "data": {"query": query}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=TOOL_CONTRACT["description"])
    parser.add_argument("--describe", action="store_true", help="Emit compact JSON tool contract.")
    parser.add_argument("--query", default="", help="Input query string.")
    args = parser.parse_args(argv)

    if args.describe:
        print(json.dumps(TOOL_CONTRACT, separators=(",", ":")))
        return 0

    try:
        result = run_tool(args.query)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
