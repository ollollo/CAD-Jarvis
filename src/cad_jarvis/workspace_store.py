"""Safe workspace storage and ring-buffered .scad snapshot rollback."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

MAX_SNAPSHOTS = 20

_PART_FILENAME_RE = re.compile(r"^[a-z0-9_]+\.scad$")
_PARAM_NAME_RE = re.compile(r"^\$?[A-Za-z_][A-Za-z0-9_]*$")
_FORBIDDEN_STR_CHARS = re.compile(r'[;{}\r\n"\\()]|//|/\*|\*/')

_DEFAULT_PARAMS_SCAD = (
    "// CAD-Jarvis parametric design variables\n"
    "$fn = 48;\nlength = 80;\nwidth = 50;\nheight = 24;\nwall = 3.0;\n"
)
_DEFAULT_ASSEMBLY_SCAD = (
    "include <BOSL2/std.scad>\ninclude <params.scad>\n\n"
    "// Assemble parts from parts/*.scad below\n"
    "cuboid([length, width, height], anchor = BOTTOM);\n"
)


@dataclass(frozen=True)
class SnapshotInfo:
    """Metadata for a stored .scad workspace snapshot."""

    snapshot_id: str
    path: Path
    reason: str
    created_at: str
    file_count: int


@dataclass(frozen=True)
class WorkspaceState:
    """Current parametric workspace snapshot for agents and tools."""

    workspace_dir: Path
    params_text: str
    parts: list[str]
    assembly_text: str
    summary: dict[str, Any] | None = None
    snapshot_count: int = 0
    errors: list[str] = field(default_factory=list)


def _format_param_value(name: str, value: int | float | bool | str) -> str:
    if not _PARAM_NAME_RE.match(name):
        raise ValueError(f"Invalid OpenSCAD parameter name: {name!r}")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError(f"Non-finite numeric value for {name!r}: {value!r}")
        return str(value)
    if isinstance(value, str):
        if _FORBIDDEN_STR_CHARS.search(value):
            raise ValueError(f"Unsafe characters in string value for {name!r}; code injection is blocked.")
        return f'"{value}"'
    raise ValueError(f"Unsupported parameter value type for {name!r}: {type(value).__name__}")


class WorkspaceStore:
    """Confined file manager for workspace/*.scad with snapshot rollback."""

    def __init__(self, workspace_dir: str | Path, max_snapshots: int = MAX_SNAPSHOTS) -> None:
        raw_root = Path(workspace_dir)
        if raw_root.exists() and raw_root.is_symlink():
            raise ValueError(f"Workspace root must not be a symlink: {raw_root}")
        self.root = raw_root.resolve()
        self.max_snapshots = max(1, int(max_snapshots))

    def _resolve_inside(self, relative_path: str | Path) -> Path:
        rel_str = str(relative_path)
        if "\x00" in rel_str:
            raise ValueError("Path contains NUL byte.")
        rel = Path(rel_str)
        if rel.is_absolute() or rel.drive or ".." in rel.parts:
            raise ValueError(f"Path traversal or absolute path blocked: {relative_path!r}")
        current = self.root
        for part in rel.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError(f"Symlink escape blocked inside workspace: {relative_path!r}")
        resolved = current.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(f"Resolved path escapes workspace root: {relative_path!r}") from exc
        return resolved

    @property
    def params_path(self) -> Path:
        return self._resolve_inside("params.scad")

    @property
    def assembly_path(self) -> Path:
        return self._resolve_inside("assembly.scad")

    @property
    def parts_dir(self) -> Path:
        return self._resolve_inside("parts")

    @property
    def build_dir(self) -> Path:
        return self._resolve_inside("build")

    @property
    def snapshots_dir(self) -> Path:
        return self._resolve_inside(".snapshots")

    def init_workspace(self, overwrite: bool = False) -> WorkspaceState:
        """Create base skeleton (params.scad, parts/, assembly.scad, build/, .snapshots/)."""
        for folder in (self.root, self.parts_dir, self.build_dir, self.snapshots_dir):
            folder.mkdir(parents=True, exist_ok=True)
        if overwrite or not self.params_path.is_file():
            self.params_path.write_text(_DEFAULT_PARAMS_SCAD, encoding="utf-8")
        if overwrite or not self.assembly_path.is_file():
            self.assembly_path.write_text(_DEFAULT_ASSEMBLY_SCAD, encoding="utf-8")
        return self.get_state()

    def _list_snapshot_files(self) -> list[Path]:
        if not self.snapshots_dir.is_dir():
            return []
        return sorted(p for p in self.snapshots_dir.glob("*.json") if p.is_file() and not p.is_symlink())

    def _collect_scad_files(self) -> dict[str, str]:
        files: dict[str, str] = {}
        for top_name in ("params.scad", "assembly.scad"):
            target = self._resolve_inside(top_name)
            if target.is_file():
                files[top_name] = target.read_text(encoding="utf-8")
        if self.parts_dir.is_dir():
            for part in sorted(self.parts_dir.glob("*.scad")):
                if part.is_symlink() or not part.is_file() or not _PART_FILENAME_RE.match(part.name):
                    continue
                self._resolve_inside(Path("parts") / part.name)
                files[f"parts/{part.name}"] = part.read_text(encoding="utf-8")
        return files

    def _load_latest_summary(self) -> dict[str, Any] | None:
        if not self.build_dir.is_dir():
            return None
        preferred = self._resolve_inside(Path("build") / "summary.json")
        candidates = (
            [preferred]
            if preferred.is_file()
            else sorted(self.build_dir.glob("*summary*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        )
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                continue
        return None

    def get_state(self) -> WorkspaceState:
        """Return params.scad, parts list, assembly.scad, latest summary.json, and snapshot count."""
        params_text = self.params_path.read_text(encoding="utf-8") if self.params_path.is_file() else ""
        assembly_text = self.assembly_path.read_text(encoding="utf-8") if self.assembly_path.is_file() else ""
        parts = (
            sorted(
                p.name
                for p in self.parts_dir.glob("*.scad")
                if p.is_file() and not p.is_symlink() and _PART_FILENAME_RE.match(p.name)
            )
            if self.parts_dir.is_dir()
            else []
        )
        return WorkspaceState(
            workspace_dir=self.root,
            params_text=params_text,
            parts=parts,
            assembly_text=assembly_text,
            summary=self._load_latest_summary(),
            snapshot_count=len(self._list_snapshot_files()),
        )

    def create_snapshot(self, reason: str) -> SnapshotInfo:
        """Store a text snapshot of .scad files (excluding build/) with a ring buffer."""
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        existing = self._list_snapshot_files()
        next_seq = int(existing[-1].stem.split("_", 1)[0]) + 1 if existing and existing[-1].stem.split("_", 1)[0].isdigit() else 1

        now = datetime.now(timezone.utc)
        snap_id = f"{next_seq:06d}_{now.strftime('%Y%m%dT%H%M%S%fZ')}"
        snap_path = self._resolve_inside(Path(".snapshots") / f"{snap_id}.json")
        files = self._collect_scad_files()
        payload = {
            "snapshot_id": snap_id,
            "reason": str(reason).strip() or "manual",
            "created_at": now.isoformat(),
            "files": files,
        }
        snap_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

        all_snaps = self._list_snapshot_files()
        while len(all_snaps) > self.max_snapshots:
            all_snaps.pop(0).unlink(missing_ok=True)

        return SnapshotInfo(snap_id, snap_path, payload["reason"], payload["created_at"], len(files))

    def update_params(self, updates: Mapping[str, int | float | bool | str]) -> Path:
        """Safely update OpenSCAD variables in params.scad while preserving comments."""
        if not updates:
            return self.params_path
        formatted = {key: _format_param_value(key, val) for key, val in updates.items()}
        self.root.mkdir(parents=True, exist_ok=True)
        self.create_snapshot(f"update_params:{','.join(sorted(formatted))}")

        existing_text = self.params_path.read_text(encoding="utf-8") if self.params_path.is_file() else ""
        remaining = dict(formatted)
        out_lines: list[str] = []
        for line in existing_text.splitlines():
            replaced = False
            for key, val_str in list(remaining.items()):
                match = re.match(
                    rf"^(\s*){re.escape(key)}(\s*=\s*)([^;\r\n]+)(;)(\s*(?://.*|/\*.*\*/)?\s*)$",
                    line,
                )
                if match:
                    out_lines.append(f"{match.group(1)}{key}{match.group(2)}{val_str}{match.group(4)}{match.group(5)}")
                    del remaining[key]
                    replaced = True
                    break
            if not replaced:
                out_lines.append(line)
        for key, val_str in remaining.items():
            out_lines.append(f"{key} = {val_str};")

        self.params_path.write_text("\n".join(out_lines) + ("\n" if out_lines else ""), encoding="utf-8")
        return self.params_path

    def write_part(self, filename: str, code: str) -> Path:
        """Validate part filename strictly, snapshot workspace, and write workspace/parts/<filename>."""
        if not isinstance(filename, str) or not _PART_FILENAME_RE.match(filename):
            raise ValueError(f"Invalid part filename {filename!r}; must match ^[a-z0-9_]+\\.scad$.")
        target = self._resolve_inside(Path("parts") / filename)
        self.parts_dir.mkdir(parents=True, exist_ok=True)
        self.create_snapshot(f"write_part:{filename}")
        target.write_text(code, encoding="utf-8")
        return target

    def write_assembly(self, code: str) -> Path:
        """Snapshot workspace and write workspace/assembly.scad strictly inside workspace/."""
        if not isinstance(code, str) or not code.strip():
            raise ValueError("Assembly code must be a non-empty string.")
        target = self.assembly_path
        self.root.mkdir(parents=True, exist_ok=True)
        self.create_snapshot("write_assembly")
        target.write_text(code, encoding="utf-8")
        return target

    def rollback(self, steps: int = 1) -> SnapshotInfo:
        """Restore .scad files from N snapshots back and trim newer snapshots."""
        if steps < 1:
            raise ValueError("rollback steps must be >= 1.")
        snaps = self._list_snapshot_files()
        if len(snaps) < steps:
            raise ValueError(f"Cannot rollback {steps} step(s); only {len(snaps)} snapshot(s) available.")

        target_snap = snaps[-steps]
        payload = json.loads(target_snap.read_text(encoding="utf-8"))
        snap_files = payload.get("files")
        if not isinstance(snap_files, dict):
            raise ValueError(f"Corrupt snapshot payload: {target_snap.name}")

        self.parts_dir.mkdir(parents=True, exist_ok=True)
        restored: set[Path] = set()
        for rel_name, content in snap_files.items():
            if isinstance(rel_name, str) and isinstance(content, str):
                dest = self._resolve_inside(rel_name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8")
                restored.add(dest)

        for part in list(self.parts_dir.glob("*.scad")):
            if part.is_file() and not part.is_symlink() and part.resolve() not in restored:
                part.unlink(missing_ok=True)
        for top_name in ("params.scad", "assembly.scad"):
            top_path = self._resolve_inside(top_name)
            if top_path.is_file() and top_path.resolve() not in restored:
                top_path.unlink(missing_ok=True)

        for consumed in snaps[-steps:]:
            consumed.unlink(missing_ok=True)

        return SnapshotInfo(
            str(payload.get("snapshot_id", target_snap.stem)),
            target_snap,
            str(payload.get("reason", "")),
            str(payload.get("created_at", "")),
            len(restored),
        )
