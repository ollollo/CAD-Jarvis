#!/usr/bin/env python3
"""Code Mode CLI starter utility: inspect repository skills, tools, and rule budgets."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

TOOL_CONTRACT: dict[str, Any] = {
    "name": "repo-inspect",
    "version": "1.0.0",
    "description": "Inspect project-seed repository skills, CLI tools, and rule file byte budgets as compact JSON.",
    "arguments": [
        {
            "name": "--describe",
            "type": "boolean",
            "required": False,
            "description": "Print this compact JSON tool contract and exit.",
        },
        {
            "name": "--root",
            "type": "path",
            "required": False,
            "default": ".",
            "description": "Repository root directory to inspect.",
        },
        {
            "name": "--max-rule-bytes",
            "type": "integer",
            "required": False,
            "default": 24576,
            "description": "Byte ceiling used to flag oversized rule files.",
        },
    ],
    "returns": {
        "type": "object",
        "fields": ["root", "skills", "tools", "rule_budgets"],
    },
    "examples": [
        "python .agents/tools/repo_inspect.py --describe",
        "python .agents/tools/repo_inspect.py --root .",
    ],
}


def inspect_repo(root: Path, max_rule_bytes: int) -> dict[str, Any]:
    skills_dir = root / ".agents" / "skills"
    skills: list[str] = []
    if skills_dir.is_dir():
        for entry in sorted(skills_dir.iterdir()):
            if entry.is_dir() and (entry / "SKILL.md").is_file():
                skills.append(entry.name)

    tools_dir = root / ".agents" / "tools"
    tools: list[str] = []
    if tools_dir.is_dir():
        for entry in sorted(tools_dir.iterdir()):
            if entry.is_file() and entry.suffix == ".py" and not entry.name.startswith("_"):
                tools.append(entry.relative_to(root).as_posix())

    rule_candidates: list[Path] = [
        root / "AGENTS.md",
        root / "CLAUDE.md",
        root / ".seed" / "templates" / "AGENTS.md.tmpl",
    ]
    rules_dir = root / ".agents" / "rules"
    if rules_dir.is_dir():
        rule_candidates.extend(sorted(rules_dir.glob("*.md")))
    profiles_dir = root / ".seed" / "model-profiles"
    if profiles_dir.is_dir():
        rule_candidates.extend(sorted(profiles_dir.glob("*.md")))

    rule_budgets: list[dict[str, Any]] = []
    for candidate in rule_candidates:
        if candidate.is_file():
            size = candidate.stat().st_size
            rule_budgets.append(
                {
                    "path": candidate.relative_to(root).as_posix(),
                    "bytes": size,
                    "within_limit": size <= max_rule_bytes,
                }
            )

    return {
        "root": str(root.resolve()),
        "skills": skills,
        "tools": tools,
        "rule_budgets": rule_budgets,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=TOOL_CONTRACT["description"])
    parser.add_argument("--describe", action="store_true", help="Emit compact JSON tool contract.")
    parser.add_argument("--root", type=Path, default=Path("."), help="Repository root directory.")
    parser.add_argument(
        "--max-rule-bytes",
        type=int,
        default=24576,
        help="Maximum allowed bytes per rule file (default: 24576).",
    )
    args = parser.parse_args(argv)

    if args.describe:
        print(json.dumps(TOOL_CONTRACT, separators=(",", ":")))
        return 0

    root = args.root.resolve()
    if not root.is_dir():
        print(json.dumps({"error": f"Root directory not found: {root}"}), file=sys.stderr)
        return 1

    report = inspect_repo(root, args.max_rule_bytes)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
