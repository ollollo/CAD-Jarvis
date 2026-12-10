#!/usr/bin/env python3
"""Safely preview and apply upstream template updates guided by `.seed/manifest.json`."""

from __future__ import annotations

import argparse
import difflib
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv"}


@dataclass(frozen=True)
class FileChange:
    rel_path: str
    action: str  # "ADD" | "UPDATE" | "UNCHANGED"
    diff: str


def _is_protected(rel_posix: str, protected: set[str]) -> bool:
    for p in protected:
        norm = p.rstrip("/")
        if rel_posix == norm or rel_posix.startswith(norm + "/"):
            return True
    return False


def _collect_upstream_files(source_root: Path, upstream_paths: list[str], protected: set[str]) -> list[str]:
    collected: list[str] = []
    for entry in upstream_paths:
        target = source_root / entry
        if not target.exists():
            continue
        if target.is_file():
            rel = target.relative_to(source_root).as_posix()
            if not _is_protected(rel, protected):
                collected.append(rel)
        elif target.is_dir():
            for item in sorted(target.rglob("*")):
                if any(part in _SKIP_DIRS for part in item.parts):
                    continue
                if item.is_file():
                    rel = item.relative_to(source_root).as_posix()
                    if not _is_protected(rel, protected):
                        collected.append(rel)
    return sorted(dict.fromkeys(collected))


def _compute_changes(target_root: Path, source_root: Path) -> tuple[dict[str, Any], list[FileChange]]:
    src_manifest_path = source_root / ".seed" / "manifest.json"
    if not src_manifest_path.is_file():
        raise FileNotFoundError(f"Upstream source is missing .seed/manifest.json: {src_manifest_path}")

    src_manifest = json.loads(src_manifest_path.read_text(encoding="utf-8"))
    dst_manifest_path = target_root / ".seed" / "manifest.json"
    dst_protected: set[str] = set()
    if dst_manifest_path.is_file():
        dst_manifest = json.loads(dst_manifest_path.read_text(encoding="utf-8"))
        dst_protected.update(dst_manifest.get("protected_paths") or [])
    dst_protected.update(src_manifest.get("protected_paths") or [])

    upstream_files = _collect_upstream_files(
        source_root,
        list(src_manifest.get("upstream_paths") or []),
        dst_protected,
    )

    changes: list[FileChange] = []
    for rel in upstream_files:
        src_file = source_root / rel
        dst_file = target_root / rel
        src_bytes = src_file.read_bytes()

        if not dst_file.exists():
            src_lines = src_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
            diff_text = "".join(
                difflib.unified_diff([], src_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}")
            )
            changes.append(FileChange(rel_path=rel, action="ADD", diff=diff_text))
            continue

        dst_bytes = dst_file.read_bytes()
        if src_bytes == dst_bytes:
            changes.append(FileChange(rel_path=rel, action="UNCHANGED", diff=""))
            continue

        dst_lines = dst_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
        src_lines = src_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
        diff_text = "".join(
            difflib.unified_diff(dst_lines, src_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}")
        )
        changes.append(FileChange(rel_path=rel, action="UPDATE", diff=diff_text))

    return src_manifest, changes


def sync_from_source(target_root: Path, source_root: Path, apply: bool = False) -> list[FileChange]:
    target_root = target_root.resolve()
    source_root = source_root.resolve()
    _, changes = _compute_changes(target_root, source_root)

    if apply:
        for ch in changes:
            if ch.action in {"ADD", "UPDATE"}:
                src_file = source_root / ch.rel_path
                dst_file = target_root / ch.rel_path
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)

    return changes


def _clone_remote(remote: str, ref: str | None, dest: Path) -> None:
    cmd = ["git", "clone", "--depth", "1"]
    if ref:
        cmd.extend(["--branch", ref])
    cmd.extend([remote, str(dest)])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git clone failed ({proc.returncode}): {proc.stderr.strip()}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync upstream project-seed files by .seed/manifest.json (dry-run diff preview by default)."
    )
    parser.add_argument("--root", type=Path, default=Path("."), help="Target project root (default: .)")
    source_group = parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--source", type=Path, help="Local path to upstream project-seed directory.")
    source_group.add_argument("--remote", help="Git remote URL of upstream project-seed repository.")
    parser.add_argument("--ref", help="Optional branch or tag when using --remote.")
    parser.add_argument("--apply", action="store_true", help="Apply upstream changes (default is dry-run diff preview).")
    parser.add_argument("--no-diff", action="store_true", help="Suppress unified diff output.")
    args = parser.parse_args(argv)

    try:
        if args.source:
            changes = sync_from_source(args.root, args.source, apply=args.apply)
        else:
            with tempfile.TemporaryDirectory(prefix="seed-sync-") as tmp:
                clone_dir = Path(tmp) / "upstream"
                _clone_remote(args.remote, args.ref, clone_dir)
                changes = sync_from_source(args.root, clone_dir, apply=args.apply)
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    added = [c for c in changes if c.action == "ADD"]
    updated = [c for c in changes if c.action == "UPDATE"]
    unchanged = [c for c in changes if c.action == "UNCHANGED"]

    mode_label = "APPLIED" if args.apply else "DRY-RUN"
    print(f"[{mode_label}] Upstream sync summary: {len(added)} add, {len(updated)} update, {len(unchanged)} unchanged.")
    for ch in [*added, *updated]:
        print(f"  - [{ch.action}] {ch.rel_path}")
        if not args.no_diff and ch.diff:
            print(ch.diff.rstrip())

    if args.apply and (added or updated):
        print("\nNext steps: run `python .seed/scripts/hydrate.py --sync-adapters` and `python .seed/scripts/verify.py`.")
    elif not args.apply and (added or updated):
        print("\nRe-run with `--apply` to write these upstream updates.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
