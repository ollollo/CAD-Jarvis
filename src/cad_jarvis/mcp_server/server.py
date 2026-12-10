#!/usr/bin/env python3
"""Local stdio MCP server orchestrating the CAD-Jarvis parametric core.

Implements JSON-RPC 2.0 over stdio via the official `mcp` SDK (`MCPServer` +
Pydantic JSON schemas). Diagnostics log strictly to `sys.stderr` so `sys.stdout`
remains clean for MCP protocol frames.
"""

from __future__ import annotations

import base64
import logging
import os
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from cad_jarvis.mesh_audit import BoundingBox, MeshAuditResult, audit_binary_stl
from cad_jarvis.scad_runner import (
    DEFAULT_TIMEOUT_SECONDS,
    _run_openscad,
    compile_stl,
    parse_summary_json,
    resolve_openscad_bin,
)
from cad_jarvis.vision_grid import render_multiview as core_render_multiview
from cad_jarvis.workspace_store import MAX_SNAPSHOTS, WorkspaceStore

SERVER_INFO: dict[str, str] = {"name": "cad_jarvis_mcp", "version": "0.1.0"}
ParamScalar = float | int | bool | str
_DEFAULT_WORKSPACE = Path(__file__).resolve().parents[3] / "workspace"
logger = logging.getLogger("cad_jarvis.mcp_server")


def _configure_stderr_logging() -> None:
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root_logger.addHandler(handler)
    root_logger.setLevel(logging.WARNING)


def _resolve_workspace_dir(workspace_dir: str | Path | None = None) -> Path:
    if workspace_dir is not None:
        return Path(workspace_dir)
    env_dir = (os.environ.get("CAD_JARVIS_WORKSPACE") or "").strip()
    return Path(env_dir) if env_dir else _DEFAULT_WORKSPACE


def _bbox_dict(bbox: BoundingBox | None) -> dict[str, list[float]] | None:
    return None if bbox is None else {"min": list(bbox.min), "max": list(bbox.max), "size": list(bbox.size)}


def _audit_dict(audit: MeshAuditResult | None) -> dict[str, Any] | None:
    if audit is None:
        return None
    return {
        "ok": audit.ok,
        "file_size": audit.file_size,
        "triangle_count": audit.triangle_count,
        "bounding_box": _bbox_dict(audit.bounding_box),
        "signed_volume_mm3": round(audit.signed_volume_mm3, 3),
        "volume_cm3": round(audit.volume_cm3, 4),
        "inverted_normals": audit.inverted_normals,
        "boundary_edges": audit.boundary_edges,
        "non_manifold_edges": audit.non_manifold_edges,
        "shell_count": audit.shell_count,
        "is_watertight": audit.is_watertight,
        "summary_simple": audit.summary_simple,
        "errors": list(audit.errors),
    }


def _compile_3mf(scad_path: Path, dst_path: Path, summary_path: Path, timeout: float) -> dict[str, Any]:
    openscad_bin, _, err = resolve_openscad_bin()
    if openscad_bin is None:
        return {"ok": False, "duration_ms": 0.0, "output_bytes": 0, "summary": None, "warnings": [], "errors": [err or "openscad.com not found"]}
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        openscad_bin, "--backend=manifold", "--hardwarnings", "--export-format=3mf",
        "--summary=geometry", "--summary=bounding-box", f"--summary-file={summary_path}",
        "-D", "$fn=64", "-o", str(dst_path), str(scad_path),
    ]
    rc, warnings, errors, duration_ms, timed_out = _run_openscad(cmd, timeout=timeout)
    out_bytes = dst_path.stat().st_size if dst_path.is_file() else 0
    if timed_out:
        return {"ok": False, "duration_ms": duration_ms, "output_bytes": out_bytes, "summary": None, "warnings": warnings, "errors": [f"OpenSCAD 3MF export timed out after {timeout}s", *errors]}
    summary = parse_summary_json(summary_path)
    ok = rc == 0 and dst_path.is_file() and out_bytes > 0
    if not ok and not errors:
        errors.append(f"OpenSCAD 3MF export failed with exit code {rc}.")
    return {"ok": ok, "duration_ms": duration_ms, "output_bytes": out_bytes, "summary": summary, "warnings": warnings, "errors": errors}


def create_server(workspace_dir: str | Path | None = None, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> MCPServer:
    """Create a configured CAD-Jarvis MCPServer bound strictly to `workspace/`."""
    store = WorkspaceStore(_resolve_workspace_dir(workspace_dir))
    mcp = MCPServer(
        name=SERVER_INFO["name"],
        version=SERVER_INFO["version"],
        instructions="Local parametric CAD engine (OpenSCAD Manifold + BOSL2). All file operations are confined to workspace/.",
        log_level="WARNING",
    )

    @mcp.tool(
        name="get_project_state",
        description="Read workspace params.scad, parts/*.scad list, assembly.scad, latest summary.json, and snapshot count.",
    )
    def get_project_state() -> dict[str, Any]:
        state = store.get_state()
        return {
            "ok": True,
            "workspace_dir": str(state.workspace_dir),
            "params_text": state.params_text,
            "parts": state.parts,
            "assembly_text": state.assembly_text,
            "summary": state.summary,
            "snapshot_count": state.snapshot_count,
        }

    @mcp.tool(
        name="update_params",
        description="Atomically update numeric, boolean, or safe string variables in workspace/params.scad with automatic rollback snapshot.",
    )
    def update_params(
        updates: Annotated[dict[str, ParamScalar], Field(min_length=1, description="Mapping of OpenSCAD parameter names to new scalar values.")],
    ) -> dict[str, Any]:
        try:
            params_path = store.update_params(updates)
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "updated_keys": []}
        return {"ok": True, "params_path": str(params_path), "updated_keys": sorted(updates.keys()), "snapshot_count": store.get_state().snapshot_count}

    @mcp.tool(
        name="write_part_module",
        description="Write an isolated OpenSCAD part module into workspace/parts/<filename> with automatic rollback snapshot.",
    )
    def write_part_module(
        filename: Annotated[str, Field(pattern=r"^[a-z0-9_]+\.scad$", description="Lowercase snake_case .scad filename inside workspace/parts/.")],
        code: Annotated[str, Field(min_length=1, description="OpenSCAD source code for the part module (avoid minkowski()).")],
    ) -> dict[str, Any]:
        try:
            target = store.write_part(filename, code)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        warnings = ["Avoid minkowski() due to CPU/RAM spikes; prefer BOSL2 rounding/chamfer."] if "minkowski(" in code else []
        return {
            "ok": True,
            "filename": filename,
            "path": str(target),
            "bytes_written": len(code.encode("utf-8")),
            "snapshot_count": store.get_state().snapshot_count,
            "warnings": warnings,
        }

    @mcp.tool(
        name="write_assembly",
        description="Write workspace/assembly.scad to assemble params and parts/*.scad with automatic rollback snapshot.",
    )
    def write_assembly(
        code: Annotated[str, Field(min_length=1, description="OpenSCAD source code for workspace/assembly.scad (avoid minkowski()).")],
    ) -> dict[str, Any]:
        try:
            target = store.write_assembly(code)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        warnings = ["Avoid minkowski() due to CPU/RAM spikes; prefer BOSL2 rounding/chamfer."] if "minkowski(" in code else []
        return {
            "ok": True,
            "path": str(target),
            "bytes_written": len(code.encode("utf-8")),
            "snapshot_count": store.get_state().snapshot_count,
            "warnings": warnings,
        }

    @mcp.tool(
        name="render_multiview",
        description="Compile workspace/assembly.scad once, render 4 orthographic views (assembly or cutaway), and stitch a 1024x1024 Vision Loop PNG in workspace/build/.",
    )
    def render_multiview(
        mode: Annotated[Literal["assembly", "cutaway"], Field(description="Render mode: 'assembly' (full model) or 'cutaway' (Y-center section).")] = "assembly",
        defines: Annotated[dict[str, ParamScalar] | None, Field(description="Optional OpenSCAD -D parameter overrides for this render.")] = None,
        include_base64: Annotated[bool, Field(description="When true, include base64-encoded PNG bytes in the response.")] = False,
    ) -> dict[str, Any]:
        scad_path = store.assembly_path
        if not scad_path.is_file():
            return {"ok": False, "mode": mode, "error": f"Assembly file not found: {scad_path}"}
        out_png = store._resolve_inside(Path("build") / f"grid_{mode}.png")
        res = core_render_multiview(scad_path, out_png, store.build_dir, mode=mode, defines=defines, timeout=timeout, max_workers=2)
        payload: dict[str, Any] = {
            "ok": res.ok,
            "mode": res.mode,
            "grid_png": str(res.grid_png),
            "stl_path": str(res.stl_path),
            "bounding_box": _bbox_dict(res.bounding_box),
            "compile_ms": res.compile_ms,
            "render_ms": res.render_ms,
            "stitch_ms": res.stitch_ms,
            "total_ms": res.total_ms,
            "audit": _audit_dict(res.audit),
            "warnings": list(res.warnings),
            "errors": list(res.errors),
        }
        if include_base64 and res.ok and res.grid_png.is_file():
            payload["grid_png_base64"] = base64.b64encode(res.grid_png.read_bytes()).decode("ascii")
        return payload

    @mcp.tool(
        name="check_printability",
        description="Compile workspace/assembly.scad to binary STL and audit watertightness, volume_cm3, shell_count, boundary_edges, and non_manifold_edges.",
    )
    def check_printability() -> dict[str, Any]:
        scad_path = store.assembly_path
        if not scad_path.is_file():
            return {"ok": False, "is_watertight": False, "errors": [f"Assembly file not found: {scad_path}"]}
        stl_path = store._resolve_inside(Path("build") / "assembly.stl")
        summary_path = store._resolve_inside(Path("build") / "summary.json")
        comp = compile_stl(scad_path, stl_path, summary_path=summary_path, timeout=timeout)
        if not comp.ok:
            return {"ok": False, "stl_path": str(stl_path), "is_watertight": False, "compile_ms": comp.duration_ms, "warnings": list(comp.warnings), "errors": list(comp.errors)}
        audit = audit_binary_stl(stl_path, summary=comp.summary)
        return {
            "ok": audit.ok,
            "stl_path": str(stl_path),
            "compile_ms": comp.duration_ms,
            "is_watertight": audit.is_watertight,
            "volume_cm3": round(audit.volume_cm3, 4),
            "signed_volume_mm3": round(audit.signed_volume_mm3, 3),
            "shell_count": audit.shell_count,
            "boundary_edges": audit.boundary_edges,
            "non_manifold_edges": audit.non_manifold_edges,
            "inverted_normals": audit.inverted_normals,
            "triangle_count": audit.triangle_count,
            "bounding_box": _bbox_dict(audit.bounding_box),
            "summary_simple": audit.summary_simple,
            "warnings": list(comp.warnings),
            "errors": list(comp.errors) + list(audit.errors),
        }

    @mcp.tool(
        name="rollback_step",
        description="Restore workspace .scad files from N snapshots back in the ring buffer (without touching build/).",
    )
    def rollback_step(
        steps: Annotated[int, Field(ge=1, le=MAX_SNAPSHOTS, description="Number of snapshot steps to roll back (default: 1).")] = 1,
    ) -> dict[str, Any]:
        try:
            info = store.rollback(steps=steps)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "restored": asdict(info) | {"path": str(info.path)}, "remaining_snapshots": store.get_state().snapshot_count}

    @mcp.tool(
        name="export_manufacturing",
        description="Compile final manufacturing file ($fn=64) in STL or 3MF format into workspace/build/ for slicing.",
    )
    def export_manufacturing(
        format: Annotated[Literal["stl", "3mf"], Field(description="Target slicer export format: 'stl' (binary STL) or '3mf'.")] = "stl",
    ) -> dict[str, Any]:
        scad_path = store.assembly_path
        if not scad_path.is_file():
            return {"ok": False, "format": format, "errors": [f"Assembly file not found: {scad_path}"]}
        store.build_dir.mkdir(parents=True, exist_ok=True)
        dst_path = store._resolve_inside(Path("build") / f"export_manufacturing.{format}")
        with tempfile.TemporaryDirectory(dir=store.build_dir, prefix="mfg_") as tmp_str:
            summary_path = Path(tmp_str) / "summary.json"
            if format == "stl":
                comp = compile_stl(scad_path, dst_path, summary_path=summary_path, defines={"$fn": 64}, timeout=timeout)
                audit = audit_binary_stl(dst_path, summary=comp.summary) if comp.ok else None
                return {
                    "ok": comp.ok and bool(audit and audit.ok),
                    "format": format,
                    "fn": 64,
                    "output_path": str(dst_path),
                    "output_bytes": comp.output_bytes,
                    "duration_ms": comp.duration_ms,
                    "audit": _audit_dict(audit),
                    "warnings": list(comp.warnings),
                    "errors": list(comp.errors) + (list(audit.errors) if audit else []),
                }
            res_3mf = _compile_3mf(scad_path, dst_path, summary_path, timeout=timeout)
            return {
                "ok": res_3mf["ok"],
                "format": format,
                "fn": 64,
                "output_path": str(dst_path),
                "output_bytes": res_3mf["output_bytes"],
                "duration_ms": res_3mf["duration_ms"],
                "summary": res_3mf["summary"],
                "warnings": res_3mf["warnings"],
                "errors": res_3mf["errors"],
            }

    return mcp


def main() -> int:
    _configure_stderr_logging()
    try:
        create_server().run(transport="stdio")
        return 0
    except Exception as exc:  # pragma: no cover
        logger.exception("Fatal MCP server error: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
