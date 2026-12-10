"""Pure-stdlib binary STL mesh auditor using single-pass struct unpacking."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

_HEADER_SIZE = 84
_TRIANGLE_STRIDE = 50
_TRIANGLE_FMT = "<12fH"
_QUANT_DECIMALS = 5


@dataclass(frozen=True)
class BoundingBox:
    """Axis-aligned bounding box in millimeters."""

    min: tuple[float, float, float]
    max: tuple[float, float, float]
    size: tuple[float, float, float]

    @property
    def center(self) -> tuple[float, float, float]:
        return (
            (self.min[0] + self.max[0]) * 0.5,
            (self.min[1] + self.max[1]) * 0.5,
            (self.min[2] + self.max[2]) * 0.5,
        )


@dataclass(frozen=True)
class MeshAuditResult:
    """Structured result of single-pass binary STL integrity audit."""

    ok: bool
    stl_path: Path
    file_size: int
    triangle_count: int
    bounding_box: BoundingBox | None
    signed_volume_mm3: float
    volume_cm3: float
    inverted_normals: bool
    boundary_edges: int
    non_manifold_edges: int
    shell_count: int
    is_watertight: bool
    summary_simple: bool | None = None
    errors: list[str] = field(default_factory=list)


def _extract_summary_simple(summary: Mapping[str, Any] | None) -> bool | None:
    if not isinstance(summary, Mapping):
        return None
    if "simple" in summary and isinstance(summary["simple"], bool):
        return summary["simple"]
    geom = summary.get("geometry")
    if isinstance(geom, Mapping) and isinstance(geom.get("simple"), bool):
        return geom["simple"]
    return None


def _invalid_result(
    path: Path,
    file_size: int,
    error: str,
    summary_simple: bool | None,
) -> MeshAuditResult:
    return MeshAuditResult(
        ok=False,
        stl_path=path,
        file_size=file_size,
        triangle_count=0,
        bounding_box=None,
        signed_volume_mm3=0.0,
        volume_cm3=0.0,
        inverted_normals=False,
        boundary_edges=0,
        non_manifold_edges=0,
        shell_count=0,
        is_watertight=False,
        summary_simple=summary_simple,
        errors=[error],
    )


def audit_binary_stl(
    stl_path: str | Path,
    summary: Mapping[str, Any] | None = None,
) -> MeshAuditResult:
    """Validate a binary STL file in one pass without numpy/trimesh."""
    path = Path(stl_path)
    summary_simple = _extract_summary_simple(summary)

    if not path.is_file():
        return _invalid_result(path, 0, f"STL file not found: {path}", summary_simple)

    data = path.read_bytes()
    file_size = len(data)
    if file_size < _HEADER_SIZE:
        return _invalid_result(
            path,
            file_size,
            f"File too small for binary STL header ({file_size} < {_HEADER_SIZE} bytes).",
            summary_simple,
        )

    tri_count = struct.unpack_from("<I", data, 80)[0]
    expected_size = _HEADER_SIZE + _TRIANGLE_STRIDE * tri_count
    if tri_count == 0 or file_size != expected_size:
        return _invalid_result(
            path,
            file_size,
            (
                f"Invalid binary STL structure: tri_count={tri_count}, "
                f"file_size={file_size}, expected={expected_size}."
            ),
            summary_simple,
        )

    min_x = min_y = min_z = math.inf
    max_x = max_y = max_z = -math.inf
    signed_vol_6 = 0.0

    vertex_ids: dict[tuple[float, float, float], int] = {}
    parent: list[int] = []
    edge_counts: dict[int, int] = {}

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a: int, b: int) -> None:
        ra = find(a)
        rb = find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    def get_vid(x: float, y: float, z: float) -> int:
        key = (round(x, _QUANT_DECIMALS), round(y, _QUANT_DECIMALS), round(z, _QUANT_DECIMALS))
        vid = vertex_ids.get(key)
        if vid is None:
            vid = len(parent)
            vertex_ids[key] = vid
            parent.append(vid)
        return vid

    isfinite = math.isfinite
    view = memoryview(data)[_HEADER_SIZE:]
    for rec in struct.iter_unpack(_TRIANGLE_FMT, view):
        x1, y1, z1 = rec[3], rec[4], rec[5]
        x2, y2, z2 = rec[6], rec[7], rec[8]
        x3, y3, z3 = rec[9], rec[10], rec[11]

        if not (
            isfinite(x1) and isfinite(y1) and isfinite(z1)
            and isfinite(x2) and isfinite(y2) and isfinite(z2)
            and isfinite(x3) and isfinite(y3) and isfinite(z3)
        ):
            return _invalid_result(path, file_size, "STL contains non-finite vertex coordinates.", summary_simple)

        if x1 < min_x: min_x = x1
        if x2 < min_x: min_x = x2
        if x3 < min_x: min_x = x3
        if x1 > max_x: max_x = x1
        if x2 > max_x: max_x = x2
        if x3 > max_x: max_x = x3

        if y1 < min_y: min_y = y1
        if y2 < min_y: min_y = y2
        if y3 < min_y: min_y = y3
        if y1 > max_y: max_y = y1
        if y2 > max_y: max_y = y2
        if y3 > max_y: max_y = y3

        if z1 < min_z: min_z = z1
        if z2 < min_z: min_z = z2
        if z3 < min_z: min_z = z3
        if z1 > max_z: max_z = z1
        if z2 > max_z: max_z = z2
        if z3 > max_z: max_z = z3

        signed_vol_6 += (
            x1 * (y2 * z3 - z2 * y3)
            + y1 * (z2 * x3 - x2 * z3)
            + z1 * (x2 * y3 - y2 * x3)
        )

        v1 = get_vid(x1, y1, z1)
        v2 = get_vid(x2, y2, z2)
        v3 = get_vid(x3, y3, z3)

        union(v1, v2)
        union(v2, v3)

        for a, b in ((v1, v2), (v2, v3), (v3, v1)):
            edge_key = (a << 32) | b if a < b else (b << 32) | a
            edge_counts[edge_key] = edge_counts.get(edge_key, 0) + 1

    boundary_edges = 0
    non_manifold_edges = 0
    for count in edge_counts.values():
        if count == 1:
            boundary_edges += 1
        elif count > 2:
            non_manifold_edges += 1

    shell_count = len({find(i) for i in range(len(parent))})
    signed_volume_mm3 = signed_vol_6 / 6.0
    volume_cm3 = abs(signed_volume_mm3) / 1000.0
    inverted_normals = signed_volume_mm3 < 0.0

    bbox = BoundingBox(
        min=(round(min_x, 6), round(min_y, 6), round(min_z, 6)),
        max=(round(max_x, 6), round(max_y, 6), round(max_z, 6)),
        size=(round(max_x - min_x, 6), round(max_y - min_y, 6), round(max_z - min_z, 6)),
    )

    is_watertight = (
        tri_count > 0
        and boundary_edges == 0
        and non_manifold_edges == 0
        and not inverted_normals
        and summary_simple is not False
    )

    return MeshAuditResult(
        ok=True,
        stl_path=path,
        file_size=file_size,
        triangle_count=tri_count,
        bounding_box=bbox,
        signed_volume_mm3=signed_volume_mm3,
        volume_cm3=volume_cm3,
        inverted_normals=inverted_normals,
        boundary_edges=boundary_edges,
        non_manifold_edges=non_manifold_edges,
        shell_count=shell_count,
        is_watertight=is_watertight,
        summary_simple=summary_simple,
        errors=[],
    )
