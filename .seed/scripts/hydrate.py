#!/usr/bin/env python3
"""Hydrate a new project from `project-seed` or idempotently re-sync harness adapters (`--sync-adapters`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
_SEED_DIR = _SCRIPTS_DIR.parent
for _p in (str(_SEED_DIR), str(_SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import AdapterContext, get_adapter  # noqa: E402
from compat import HARNESSES, MODELS, validate_pair  # noqa: E402

OVERLAY_START = "<!-- SEED:MODEL_OVERLAY:START -->"
OVERLAY_END = "<!-- SEED:MODEL_OVERLAY:END -->"
ADAPTERS_START = "# SEED:ADAPTERS:START"
ADAPTERS_END = "# SEED:ADAPTERS:END"

_PRUNABLE_ADAPTER_DIRS = {
    ".codex",
    ".claude",
    ".claude/skills",
    ".agents/rules",
    ".dsh",
}


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def _replace_marker_block(
    text: str,
    start_marker: str,
    end_marker: str,
    replacement_body: str,
    *,
    append_if_missing: bool = False,
) -> str:
    start_idx = text.find(start_marker)
    end_idx = text.find(end_marker)
    block = f"{start_marker}\n{replacement_body.strip()}\n{end_marker}"

    if start_idx == -1 or end_idx == -1:
        if append_if_missing:
            sep = "\n\n" if text and not text.endswith("\n\n") else ""
            if text and not text.endswith("\n"):
                sep = "\n\n"
            return text.rstrip("\n") + (sep if text else "") + block + "\n"
        raise ValueError(f"Missing required markers {start_marker!r} .. {end_marker!r}")

    if end_idx < start_idx:
        raise ValueError(f"Malformed markers: {end_marker!r} precedes {start_marker!r}")

    before = text[:start_idx]
    after = text[end_idx + len(end_marker) :]
    return before + block + after


def _format_adapter_ignores(ignored_paths: list[str]) -> str:
    header = "# Generated harness adapter artifacts (managed by hydrate.py --sync-adapters)"
    lines = [header, *sorted(dict.fromkeys(ignored_paths))]
    return "\n".join(lines)


def _cleanup_generated_files(root: Path, generated_files: list[str]) -> None:
    resolved_root = root.resolve()
    for rel in generated_files:
        candidate = (resolved_root / rel).resolve()
        try:
            candidate.relative_to(resolved_root)
        except ValueError:
            continue
        if candidate.is_file() or candidate.is_symlink():
            candidate.unlink()

    # Prune empty adapter directories (deepest first), never touching project dirs.
    for rel_dir in sorted(_PRUNABLE_ADAPTER_DIRS, key=lambda s: s.count("/"), reverse=True):
        dir_path = resolved_root / rel_dir
        if dir_path.is_dir():
            # Clean any nested empty skill folders inside .claude/skills
            for sub in sorted(dir_path.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if sub.is_dir():
                    try:
                        sub.rmdir()
                    except OSError:
                        pass
            try:
                dir_path.rmdir()
            except OSError:
                pass


def hydrate_project(
    *,
    root: Path,
    project_name: str | None,
    harness: str | None,
    model: str | None,
    allow_proxy: bool | None,
    sync_adapters: bool,
) -> dict[str, Any]:
    root = root.resolve()
    seed_json_path = root / ".seed" / "seed.json"
    capabilities_path = root / ".seed" / "capabilities.json"
    security_path = root / ".seed" / "policies" / "security.json"
    templates_dir = root / ".seed" / "templates"
    profiles_dir = root / ".seed" / "model-profiles"

    for required in (seed_json_path, capabilities_path, security_path):
        if not required.is_file():
            raise FileNotFoundError(f"Missing required seed file: {required}")

    seed_state = _read_json(seed_json_path)
    capabilities = _read_json(capabilities_path)
    security_policy = _read_json(security_path)

    if sync_adapters:
        if not seed_state.get("hydrated"):
            raise RuntimeError(
                "Repository is not hydrated yet. Run hydrate.py with --project-name, --harness, and --model first."
            )
        final_project = project_name or seed_state.get("project_name")
        final_harness = harness or seed_state.get("harness")
        final_model = model or seed_state.get("model")
        final_proxy = seed_state.get("allow_proxy", False) if allow_proxy is None else allow_proxy
    else:
        if not project_name or not harness or not model:
            raise ValueError("Initial hydration requires --project-name, --harness, and --model.")
        final_project = project_name.strip()
        final_harness = harness
        final_model = model
        final_proxy = bool(allow_proxy)

    if not final_project:
        raise ValueError("Project name must be non-empty.")

    compat = validate_pair(str(final_harness), str(final_model), allow_proxy=bool(final_proxy))
    if not compat.ok:
        raise ValueError(compat.reason)

    profile_path = profiles_dir / f"{final_model}.md"
    if not profile_path.is_file():
        raise FileNotFoundError(f"Model profile not found: {profile_path}")
    model_profile = profile_path.read_text(encoding="utf-8").strip()

    # Clean up stale generated adapter artifacts before recompiling.
    old_generated = list(seed_state.get("generated_files") or [])
    if old_generated:
        _cleanup_generated_files(root, old_generated)

    adapter = get_adapter(str(final_harness))
    ctx = AdapterContext(
        root=root,
        project_name=str(final_project),
        harness=str(final_harness),
        model=str(final_model),
        allow_proxy=bool(final_proxy),
        capabilities=capabilities,
        security_policy=security_policy,
        model_profile=model_profile,
    )
    adapter_result = adapter.compile(ctx)
    adapter_ignores = _format_adapter_ignores(adapter_result.ignored_paths)

    agents_md_path = root / "AGENTS.md"
    arch_md_path = root / "docs" / "architecture.md"
    gitignore_path = root / ".gitignore"

    if sync_adapters:
        if not agents_md_path.is_file():
            raise FileNotFoundError(f"Cannot sync adapters: {agents_md_path} does not exist.")
        updated_agents = _replace_marker_block(
            agents_md_path.read_text(encoding="utf-8"),
            OVERLAY_START,
            OVERLAY_END,
            model_profile,
        )
        agents_md_path.write_text(updated_agents, encoding="utf-8", newline="\n")

        existing_gitignore = gitignore_path.read_text(encoding="utf-8") if gitignore_path.is_file() else ""
        updated_gitignore = _replace_marker_block(
            existing_gitignore,
            ADAPTERS_START,
            ADAPTERS_END,
            adapter_ignores,
            append_if_missing=True,
        )
        gitignore_path.write_text(updated_gitignore, encoding="utf-8", newline="\n")
    else:
        agents_tmpl = (templates_dir / "AGENTS.md.tmpl").read_text(encoding="utf-8")
        rendered_agents = (
            agents_tmpl.replace("{{PROJECT_NAME}}", str(final_project))
            .replace("{{MODEL_OVERLAY}}", model_profile)
        )
        agents_md_path.write_text(rendered_agents, encoding="utf-8", newline="\n")

        arch_tmpl = (templates_dir / "architecture.md.tmpl").read_text(encoding="utf-8")
        rendered_arch = (
            arch_tmpl.replace("{{PROJECT_NAME}}", str(final_project))
            .replace("{{HARNESS}}", str(final_harness))
            .replace("{{MODEL}}", str(final_model))
        )
        arch_md_path.parent.mkdir(parents=True, exist_ok=True)
        arch_md_path.write_text(rendered_arch, encoding="utf-8", newline="\n")

        gitignore_tmpl = (templates_dir / "gitignore.tmpl").read_text(encoding="utf-8")
        rendered_gitignore = gitignore_tmpl.replace("{{ADAPTER_IGNORES}}", adapter_ignores)
        gitignore_path.write_text(rendered_gitignore, encoding="utf-8", newline="\n")

    new_state: dict[str, Any] = {
        "schema_version": seed_state.get("schema_version", "1.0"),
        "seed_version": seed_state.get("seed_version", "0.1.0"),
        "mode": "project",
        "hydrated": True,
        "project_name": str(final_project),
        "harness": str(final_harness),
        "model": str(final_model),
        "allow_proxy": bool(final_proxy),
        "routing_mode": compat.mode,
        "generated_files": sorted(adapter_result.written_files),
    }
    _write_json(seed_json_path, new_state)
    return new_state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Initialize a project from project-seed or re-sync adapters.")
    parser.add_argument("--root", type=Path, default=Path("."), help="Target repository root (default: .)")
    parser.add_argument("--project-name", help="Project name for AGENTS.md and docs/architecture.md.")
    parser.add_argument("--harness", choices=HARNESSES, help="Target agent harness.")
    parser.add_argument("--model", choices=MODELS, help="Target model family.")
    parser.add_argument(
        "--allow-proxy",
        action="store_true",
        default=None,
        help="Allow non-native (harness, model) pairs via proxy routing.",
    )
    parser.add_argument(
        "--no-proxy",
        action="store_true",
        help="Explicitly disable proxy routing during --sync-adapters.",
    )
    parser.add_argument(
        "--sync-adapters",
        action="store_true",
        help="Idempotently recompile harness adapters and model overlay without clobbering project files.",
    )
    args = parser.parse_args(argv)

    allow_proxy: bool | None = args.allow_proxy
    if args.no_proxy:
        allow_proxy = False

    try:
        state = hydrate_project(
            root=args.root,
            project_name=args.project_name,
            harness=args.harness,
            model=args.model,
            allow_proxy=allow_proxy,
            sync_adapters=args.sync_adapters,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    action = "Synced adapters" if args.sync_adapters else "Hydrated project"
    print(
        f"[OK] {action} '{state['project_name']}' "
        f"({state['harness']} / {state['model']}, routing={state['routing_mode']}). "
        f"Generated {len(state['generated_files'])} adapter file(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
