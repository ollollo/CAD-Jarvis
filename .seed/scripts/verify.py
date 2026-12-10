#!/usr/bin/env python3
"""Machine-verifiable Definition of Done checker for `project-seed` (template and hydrated project modes)."""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
_SEED_DIR = _SCRIPTS_DIR.parent
for _p in (str(_SEED_DIR), str(_SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import enabled_mcp_servers, get_adapter  # noqa: E402
from adapters.yaml_writer import parse_frontmatter, validate_yaml_subset  # noqa: E402
from compat import MODELS, validate_pair  # noqa: E402

KEBAB_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")
MAX_RULE_BYTES_DEFAULT = 24576  # 24 KB

_LOCAL_MODULES = {
    "adapters",
    "antigravity",
    "claude_code",
    "codex",
    "compat",
    "dsh",
    "hydrate",
    "sync_seed",
    "toml_writer",
    "verify",
    "yaml_writer",
}

_SKIP_SCAN_DIRS = {".git", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache"}
_TEXT_EXTENSIONS = {
    ".md",
    ".py",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".txt",
    ".tmpl",
    ".example",
    ".gitignore",
}


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str


def _check_required_files_and_json(root: Path, results: list[CheckResult]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    required_files = [
        "AGENTS.md",
        ".gitignore",
        ".env.example",
        "docs/architecture.md",
        "docs/decisions/000-template.md",
        ".seed/manifest.json",
        ".seed/seed.json",
        ".seed/capabilities.json",
        ".seed/policies/security.json",
        ".seed/templates/AGENTS.md.tmpl",
        ".seed/templates/architecture.md.tmpl",
        ".seed/templates/gitignore.tmpl",
        *[f".seed/model-profiles/{m}.md" for m in MODELS],
    ]
    missing = [rel for rel in required_files if not (root / rel).is_file()]
    if missing:
        results.append(CheckResult("required_files", False, f"Missing required files: {', '.join(missing)}"))
    else:
        results.append(CheckResult("required_files", True, f"All {len(required_files)} required core files present."))

    loaded: dict[str, dict[str, Any]] = {}
    json_errors: list[str] = []
    for rel in (
        ".seed/manifest.json",
        ".seed/seed.json",
        ".seed/capabilities.json",
        ".seed/policies/security.json",
    ):
        path = root / rel
        if not path.is_file():
            loaded[rel] = {}
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                json_errors.append(f"{rel}: root JSON value must be an object")
            else:
                loaded[rel] = data
        except json.JSONDecodeError as exc:
            json_errors.append(f"{rel}: invalid JSON ({exc})")
            loaded[rel] = {}

    if json_errors:
        results.append(CheckResult("json_configs", False, "; ".join(json_errors)))
    else:
        results.append(CheckResult("json_configs", True, "All .seed JSON configs parsed cleanly."))

    return loaded[".seed/seed.json"], loaded[".seed/capabilities.json"], loaded[".seed/policies/security.json"]


def _check_zero_external_deps(root: Path, results: list[CheckResult]) -> None:
    allowed = set(sys.stdlib_module_names) | _LOCAL_MODULES
    scan_roots = [root / ".seed", root / "tests", root / ".agents" / "tools"]
    violations: list[str] = []
    scanned = 0

    for base in scan_roots:
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            if any(part in _SKIP_SCAN_DIRS for part in py_file.parts):
                continue
            scanned += 1
            rel = py_file.relative_to(root).as_posix()
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
            except SyntaxError as exc:
                violations.append(f"{rel}: syntax error ({exc})")
                continue

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top not in allowed:
                            violations.append(f"{rel}:{node.lineno}: forbidden import '{alias.name}'")
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0 or not node.module:
                        continue
                    top = node.module.split(".")[0]
                    if top not in allowed:
                        violations.append(f"{rel}:{node.lineno}: forbidden from-import '{node.module}'")

    if violations:
        results.append(CheckResult("zero_external_deps", False, "; ".join(violations)))
    else:
        results.append(CheckResult("zero_external_deps", True, f"AST verified {scanned} Python file(s): stdlib only."))


def _check_flat_skills(root: Path, results: list[CheckResult]) -> None:
    skills_dir = root / ".agents" / "skills"
    if not skills_dir.is_dir():
        results.append(CheckResult("flat_skills", False, "Missing .agents/skills directory."))
        return

    errors: list[str] = []
    skill_count = 0

    # Detect nested SKILL.md files deeper than .agents/skills/<skill-name>/SKILL.md
    for skill_md in sorted(skills_dir.rglob("SKILL.md")):
        rel_parts = skill_md.relative_to(skills_dir).parts
        if len(rel_parts) != 2:
            errors.append(
                f"Non-flat skill layout detected: .agents/skills/{'/'.join(rel_parts)} "
                "(must be .agents/skills/<skill-name>/SKILL.md)"
            )

    for entry in sorted(skills_dir.iterdir()):
        if entry.name.startswith("."):
            continue
        if not entry.is_dir():
            errors.append(f"Unexpected non-directory in .agents/skills/: {entry.name}")
            continue
        skill_md = entry / "SKILL.md"
        if not skill_md.is_file():
            errors.append(f"Skill folder '.agents/skills/{entry.name}' is missing SKILL.md (possible nested group).")
            continue

        skill_count += 1
        if not KEBAB_RE.match(entry.name):
            errors.append(f"Skill folder name '{entry.name}' is not lowercase kebab-case.")

        try:
            meta, _ = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        except ValueError as exc:
            errors.append(f"{skill_md.relative_to(root).as_posix()}: {exc}")
            continue

        fm_name = meta.get("name", "")
        fm_desc = meta.get("description", "")
        if fm_name != entry.name:
            errors.append(
                f"{skill_md.relative_to(root).as_posix()}: frontmatter name {fm_name!r} != folder name {entry.name!r}"
            )
        if not KEBAB_RE.match(fm_name):
            errors.append(f"{skill_md.relative_to(root).as_posix()}: frontmatter name {fm_name!r} invalid kebab-case")
        if not fm_desc.strip():
            errors.append(f"{skill_md.relative_to(root).as_posix()}: missing non-empty 'description' in frontmatter")

    if skill_count == 0:
        errors.append("No skills found in .agents/skills/.")

    if errors:
        results.append(CheckResult("flat_skills", False, "; ".join(errors)))
    else:
        results.append(CheckResult("flat_skills", True, f"Verified {skill_count} flat skill(s) with valid frontmatter."))


def _check_cli_tools_describe(root: Path, results: list[CheckResult]) -> None:
    tools_dir = root / ".agents" / "tools"
    if not tools_dir.is_dir():
        results.append(CheckResult("code_mode_cli", False, "Missing .agents/tools directory."))
        return

    tool_files = [p for p in sorted(tools_dir.glob("*.py")) if not p.name.startswith("_")]
    if not tool_files:
        results.append(CheckResult("code_mode_cli", False, "No CLI tools found in .agents/tools/."))
        return

    errors: list[str] = []
    for tool_path in tool_files:
        rel = tool_path.relative_to(root).as_posix()
        proc = subprocess.run(
            [sys.executable, str(tool_path), "--describe"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            errors.append(f"{rel} --describe exited {proc.returncode}: {proc.stderr.strip()}")
            continue
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            errors.append(f"{rel} --describe emitted invalid JSON: {exc}")
            continue
        for req_key in ("name", "version", "description", "arguments"):
            if req_key not in payload:
                errors.append(f"{rel} --describe JSON missing required field '{req_key}'")

    if errors:
        results.append(CheckResult("code_mode_cli", False, "; ".join(errors)))
    else:
        results.append(CheckResult("code_mode_cli", True, f"Verified --describe JSON contract on {len(tool_files)} CLI tool(s)."))


def _check_rule_size_limits(root: Path, security_policy: dict[str, Any], results: list[CheckResult]) -> None:
    max_bytes = int(
        (security_policy.get("skill_audit_requirements") or {}).get("max_rule_bytes", MAX_RULE_BYTES_DEFAULT)
    )
    candidates: list[Path] = [
        root / "AGENTS.md",
        root / "CLAUDE.md",
        root / ".seed" / "templates" / "AGENTS.md.tmpl",
    ]
    for folder in (root / ".agents" / "rules", root / ".seed" / "model-profiles"):
        if folder.is_dir():
            candidates.extend(sorted(folder.glob("*.md")))
    skills_dir = root / ".agents" / "skills"
    if skills_dir.is_dir():
        candidates.extend(sorted(skills_dir.glob("*/SKILL.md")))

    oversized: list[str] = []
    checked = 0
    for path in candidates:
        if not path.is_file():
            continue
        checked += 1
        size = path.stat().st_size
        if size > max_bytes:
            oversized.append(f"{path.relative_to(root).as_posix()} ({size} B > {max_bytes} B)")

    if oversized:
        results.append(CheckResult("rule_size_limit", False, "Files exceed 24 KB limit: " + ", ".join(oversized)))
    else:
        results.append(CheckResult("rule_size_limit", True, f"All {checked} rule/skill file(s) <= {max_bytes} bytes."))


def _check_secrets_and_mcp_policy(
    root: Path,
    mode: str,
    capabilities: dict[str, Any],
    security_policy: dict[str, Any],
    results: list[CheckResult],
) -> None:
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for item in security_policy.get("blocked_secret_patterns") or []:
        if isinstance(item, dict) and "regex" in item:
            patterns.append((str(item.get("id", "secret")), re.compile(str(item["regex"]))))

    hits: list[str] = []
    security_rel = ".seed/policies/security.json"
    for path in sorted(root.rglob("*")):
        if any(part in _SKIP_SCAN_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == security_rel:
            continue
        if path.suffix.lower() not in _TEXT_EXTENSIONS and path.name not in {".gitignore", ".env.example", "LICENSE"}:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for pat_id, regex in patterns:
            if regex.search(content):
                hits.append(f"{rel} matched secret pattern '{pat_id}'")

    if hits:
        results.append(CheckResult("secret_scan", False, "; ".join(hits)))
    else:
        results.append(CheckResult("secret_scan", True, "Zero hardcoded secrets detected."))

    active_mcps = enabled_mcp_servers(capabilities)
    if mode == "template":
        expected = int((security_policy.get("mcp_policy") or {}).get("default_active_servers", 0))
        if len(active_mcps) != expected:
            results.append(
                CheckResult(
                    "default_mcp_count",
                    False,
                    f"Template mode must have {expected} active MCP servers (found {len(active_mcps)}).",
                )
            )
        else:
            results.append(CheckResult("default_mcp_count", True, "Template ships with 0 active MCP servers (Code Mode first)."))
    else:
        mcp_errors: list[str] = []
        for name, cfg in active_mcps.items():
            if "env" in cfg and isinstance(cfg["env"], dict) and cfg["env"]:
                mcp_errors.append(f"MCP '{name}' uses literal 'env' map instead of 'env_refs'")
        if mcp_errors:
            results.append(CheckResult("mcp_env_policy", False, "; ".join(mcp_errors)))
        else:
            results.append(CheckResult("mcp_env_policy", True, f"MCP policy satisfied ({len(active_mcps)} active server(s))."))


def _check_hydrated_project(root: Path, seed_state: dict[str, Any], results: list[CheckResult]) -> None:
    # 1. Compatibility check
    harness = str(seed_state.get("harness") or "")
    model = str(seed_state.get("model") or "")
    allow_proxy = bool(seed_state.get("allow_proxy", False))
    compat = validate_pair(harness, model, allow_proxy=allow_proxy)
    results.append(CheckResult("compat_matrix", compat.ok, compat.reason))

    # 2. Unrendered placeholders & markers
    placeholder_errors: list[str] = []
    for rel in ("AGENTS.md", "docs/architecture.md"):
        content = (root / rel).read_text(encoding="utf-8")
        leftovers = PLACEHOLDER_RE.findall(content)
        if leftovers:
            placeholder_errors.append(f"{rel} has unrendered placeholders: {', '.join(sorted(set(leftovers)))}")
    agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
    if "<!-- SEED:MODEL_OVERLAY:START -->" not in agents_text or "<!-- SEED:MODEL_OVERLAY:END -->" not in agents_text:
        placeholder_errors.append("AGENTS.md missing SEED:MODEL_OVERLAY markers")
    if placeholder_errors:
        results.append(CheckResult("rendered_templates", False, "; ".join(placeholder_errors)))
    else:
        results.append(CheckResult("rendered_templates", True, "AGENTS.md and docs/architecture.md cleanly rendered."))

    # 3. Generated adapter files syntax & existence
    generated = list(seed_state.get("generated_files") or [])
    adapter_errors: list[str] = []
    if not generated:
        adapter_errors.append("seed.json lists zero generated_files for hydrated project.")
    for rel in generated:
        fpath = root / rel
        if not fpath.is_file():
            adapter_errors.append(f"Missing generated adapter file: {rel}")
            continue
        raw = fpath.read_text(encoding="utf-8")
        suffix = fpath.suffix.lower()
        if suffix == ".toml":
            try:
                tomllib.loads(raw)
            except tomllib.TOMLDecodeError as exc:
                adapter_errors.append(f"{rel}: invalid TOML ({exc})")
        elif suffix == ".json":
            try:
                json.loads(raw)
            except json.JSONDecodeError as exc:
                adapter_errors.append(f"{rel}: invalid JSON ({exc})")
        elif suffix in {".yaml", ".yml"}:
            y_errs = validate_yaml_subset(raw)
            if y_errs:
                adapter_errors.append(f"{rel}: invalid YAML ({'; '.join(y_errs)})")
        elif rel.startswith(".agents/rules/") and suffix == ".md":
            try:
                meta, _ = parse_frontmatter(raw)
                if not meta.get("trigger") or not meta.get("description"):
                    adapter_errors.append(f"{rel}: frontmatter requires 'trigger' and 'description'")
            except ValueError as exc:
                adapter_errors.append(f"{rel}: invalid rule frontmatter ({exc})")

    if adapter_errors:
        results.append(CheckResult("adapter_artifacts", False, "; ".join(adapter_errors)))
    else:
        results.append(CheckResult("adapter_artifacts", True, f"Validated {len(generated)} generated adapter file(s)."))

    # 4. .gitignore coverage for adapter outputs
    if compat.ok:
        adapter = get_adapter(harness)
        gitignore_lines = {
            line.strip()
            for line in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        missing_ignores = [p for p in adapter.ignored_paths() if p not in gitignore_lines]
        if missing_ignores:
            results.append(
                CheckResult("adapter_gitignore", False, f".gitignore missing adapter paths: {', '.join(missing_ignores)}")
            )
        else:
            results.append(CheckResult("adapter_gitignore", True, "All generated adapter paths are gitignored."))


def verify_repo(root: Path, mode: str = "auto") -> tuple[bool, str, list[CheckResult]]:
    root = root.resolve()
    results: list[CheckResult] = []
    seed_state, capabilities, security_policy = _check_required_files_and_json(root, results)

    effective_mode = mode
    if effective_mode == "auto":
        effective_mode = "project" if seed_state.get("hydrated") else "template"

    _check_zero_external_deps(root, results)
    _check_flat_skills(root, results)
    _check_cli_tools_describe(root, results)
    _check_rule_size_limits(root, security_policy, results)
    _check_secrets_and_mcp_policy(root, effective_mode, capabilities, security_policy, results)

    if effective_mode == "project":
        _check_hydrated_project(root, seed_state, results)

    ok = all(item.passed for item in results)
    return ok, effective_mode, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify project-seed Definition of Done invariants.")
    parser.add_argument("--root", type=Path, default=Path("."), help="Repository root to verify (default: .)")
    parser.add_argument(
        "--mode",
        choices=("auto", "template", "project"),
        default="auto",
        help="Verification mode (default: auto-detect from .seed/seed.json).",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    args = parser.parse_args(argv)

    ok, effective_mode, results = verify_repo(args.root, mode=args.mode)
    if args.as_json:
        payload = {
            "ok": ok,
            "mode": effective_mode,
            "root": str(args.root.resolve()),
            "checks": [asdict(r) for r in results],
        }
        print(json.dumps(payload, indent=2))
    else:
        print(f"project-seed verify (mode={effective_mode}, root={args.root.resolve()}):")
        for item in results:
            tag = "PASS" if item.passed else "FAIL"
            print(f"  [{tag}] {item.name}: {item.detail}")
        summary = "ALL CHECKS PASSED" if ok else "VERIFICATION FAILED"
        print(f"\nResult: {summary} ({sum(r.passed for r in results)}/{len(results)})")

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
