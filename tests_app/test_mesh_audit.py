"""Unit tests for pure-stdlib binary STL auditor (`cad_jarvis.mesh_audit`)."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from cad_jarvis.mesh_audit import audit_binary_stl

Triangle = tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]


def _cube_triangles(
    ox: float = 0.0,
    oy: float = 0.0,
    oz: float = 0.0,
    size: float = 10.0,
    *,
    invert: bool = False,
) -> list[Triangle]:
    """Generate 12 outward-oriented (CCW) triangles for an axis-aligned cube."""
    x0, y0, z0 = ox, oy, oz
    x1, y1, z1 = ox + size, oy + size, oz + size
    v = [
        (x0, y0, z0),  # 0
        (x1, y0, z0),  # 1
        (x1, y1, z0),  # 2
        (x0, y1, z0),  # 3
        (x0, y0, z1),  # 4
        (x1, y0, z1),  # 5
        (x1, y1, z1),  # 6
        (x0, y1, z1),  # 7
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),  # bottom (-Z)
        (4, 5, 6), (4, 6, 7),  # top (+Z)
        (0, 1, 5), (0, 5, 4),  # front (-Y)
        (3, 7, 6), (3, 6, 2),  # back (+Y)
        (0, 4, 7), (0, 7, 3),  # left (-X)
        (1, 2, 6), (1, 6, 5),  # right (+X)
    ]
    tris: list[Triangle] = []
    for a, b, c in faces:
        tris.append((v[a], v[c], v[b]) if invert else (v[a], v[b], v[c]))
    return tris


def _write_binary_stl(path: Path, triangles: list[Triangle]) -> Path:
    header = b"CAD-Jarvis synthetic binary STL".ljust(80, b"\x00")
    chunks = [header, struct.pack("<I", len(triangles))]
    for v1, v2, v3 in triangles:
        chunks.append(
            struct.pack(
                "<12fH",
                0.0, 0.0, 0.0,
                v1[0], v1[1], v1[2],
                v2[0], v2[1], v2[2],
                v3[0], v3[1], v3[2],
                0,
            )
        )
    path.write_bytes(b"".join(chunks))
    return path


class TestMeshAudit(unittest.TestCase):
    def test_synthetic_unit_cm3_cube_watertight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stl = _write_binary_stl(Path(tmp) / "cube.stl", _cube_triangles(size=10.0))
            res = audit_binary_stl(stl, summary={"simple": True})

        self.assertTrue(res.ok)
        self.assertEqual(res.triangle_count, 12)
        self.assertAlmostEqual(res.signed_volume_mm3, 1000.0, places=4)
        self.assertAlmostEqual(res.volume_cm3, 1.0, places=6)
        self.assertFalse(res.inverted_normals)
        self.assertEqual(res.boundary_edges, 0)
        self.assertEqual(res.non_manifold_edges, 0)
        self.assertEqual(res.shell_count, 1)
        self.assertTrue(res.is_watertight)
        self.assertIsNotNone(res.bounding_box)
        assert res.bounding_box is not None
        self.assertEqual(res.bounding_box.min, (0.0, 0.0, 0.0))
        self.assertEqual(res.bounding_box.max, (10.0, 10.0, 10.0))
        self.assertEqual(res.bounding_box.size, (10.0, 10.0, 10.0))

    def test_cube_missing_face_has_boundary_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Drop top face (2 triangles) -> 4 open boundary edges
            tris = _cube_triangles(size=10.0)
            del tris[2:4]
            stl = _write_binary_stl(Path(tmp) / "open_cube.stl", tris)
            res = audit_binary_stl(stl)

        self.assertTrue(res.ok)
        self.assertEqual(res.triangle_count, 10)
        self.assertGreater(res.boundary_edges, 0)
        self.assertEqual(res.boundary_edges, 4)
        self.assertFalse(res.is_watertight)

    def test_two_disconnected_cubes_report_two_shells(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tris = _cube_triangles(0.0, 0.0, 0.0, 10.0) + _cube_triangles(25.0, 0.0, 0.0, 10.0)
            stl = _write_binary_stl(Path(tmp) / "two_cubes.stl", tris)
            res = audit_binary_stl(stl)

        self.assertTrue(res.ok)
        self.assertEqual(res.triangle_count, 24)
        self.assertEqual(res.shell_count, 2)
        self.assertAlmostEqual(res.volume_cm3, 2.0, places=6)
        self.assertTrue(res.is_watertight)

    def test_inverted_normals_and_summary_simple_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inv_stl = _write_binary_stl(Path(tmp) / "inv.stl", _cube_triangles(size=10.0, invert=True))
            inv_res = audit_binary_stl(inv_stl)
            self.assertTrue(inv_res.ok)
            self.assertTrue(inv_res.inverted_normals)
            self.assertFalse(inv_res.is_watertight)

            ok_stl = _write_binary_stl(Path(tmp) / "ok.stl", _cube_triangles(size=10.0))
            non_simple = audit_binary_stl(ok_stl, summary={"simple": False})
            self.assertTrue(non_simple.ok)
            self.assertFalse(non_simple.is_watertight)

    def test_corrupt_and_ascii_stl_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ascii_stl = tmp_path / "ascii.stl"
            ascii_stl.write_text(
                "solid test\n"
                "  facet normal 0 0 1\n"
                "    outer loop\n"
                "      vertex 0 0 0\n"
                "      vertex 1 0 0\n"
                "      vertex 0 1 0\n"
                "    endloop\n"
                "  endfacet\n"
                "endsolid test\n",
                encoding="utf-8",
            )
            res_ascii = audit_binary_stl(ascii_stl)
            self.assertFalse(res_ascii.ok)
            self.assertFalse(res_ascii.is_watertight)
            self.assertTrue(res_ascii.errors)

            truncated = tmp_path / "truncated.stl"
            truncated.write_bytes(b"short" * 5)
            res_trunc = audit_binary_stl(truncated)
            self.assertFalse(res_trunc.ok)
            self.assertFalse(res_trunc.is_watertight)

            missing = audit_binary_stl(tmp_path / "missing.stl")
            self.assertFalse(missing.ok)


if __name__ == "__main__":
    unittest.main()
