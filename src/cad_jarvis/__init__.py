"""CAD-Jarvis lightweight parametric CAD core (Stage 3)."""

from cad_jarvis.mesh_audit import BoundingBox, MeshAuditResult, audit_binary_stl
from cad_jarvis.scad_runner import (
    CAMERA_PRESETS,
    CompileResult,
    RenderResult,
    compile_stl,
    render_png,
    resolve_openscad_bin,
)
from cad_jarvis.vision_grid import VisionGridResult, render_multiview, stitch_views
from cad_jarvis.workspace_store import (
    MAX_SNAPSHOTS,
    SnapshotInfo,
    WorkspaceState,
    WorkspaceStore,
)

__all__ = [
    "BoundingBox",
    "CAMERA_PRESETS",
    "CompileResult",
    "MAX_SNAPSHOTS",
    "MeshAuditResult",
    "RenderResult",
    "SnapshotInfo",
    "VisionGridResult",
    "WorkspaceState",
    "WorkspaceStore",
    "audit_binary_stl",
    "compile_stl",
    "render_multiview",
    "render_png",
    "resolve_openscad_bin",
    "stitch_views",
]
