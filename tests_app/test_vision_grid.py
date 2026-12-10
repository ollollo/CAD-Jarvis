"""Unit and live integration tests for 4-view Vision Loop (`cad_jarvis.vision_grid`)."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from cad_jarvis.mesh_audit import BoundingBox
from cad_jarvis.scad_runner import CompileResult, RenderResult, resolve_openscad_bin
from cad_jarvis.vision_grid import VIEWS, build_proxy_scad, render_multiview, stitch_views

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_SCAD = REPO_ROOT / "workspace" / "examples" / "bench_enclosure.scad"


def _openscad_available() -> bool:
    bin_path, _, _ = resolve_openscad_bin()
    return bool(bin_path) and BENCH_SCAD.is_file()


def _write_minimal_cube_stl(path: Path) -> Path:
    verts = [
        (0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 10.0, 0.0), (0.0, 10.0, 0.0),
        (0.0, 0.0, 10.0), (10.0, 0.0, 10.0), (10.0, 10.0, 10.0), (0.0, 10.0, 10.0),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (3, 7, 6), (3, 6, 2),
        (0, 4, 7), (0, 7, 3), (1, 2, 6), (1, 6, 5),
    ]
    chunks = [b"synthetic".ljust(80, b"\x00"), struct.pack("<I", len(faces))]
    for a, b, c in faces:
        va, vb, vc = verts[a], verts[b], verts[c]
        chunks.append(struct.pack("<12fH", 0, 0, 0, *va, *vb, *vc, 0))
    path.write_bytes(b"".join(chunks))
    return path


class TestVisionGridUnit(unittest.TestCase):
    def test_build_proxy_scad_uses_posix_slashes(self) -> None:
        bbox = BoundingBox(min=(-40.0, -25.0, 0.0), max=(40.0, 25.0, 24.0), size=(80.0, 50.0, 24.0))
        with tempfile.TemporaryDirectory() as tmp:
            stl = Path(tmp) / "nested" / "model.stl"
            asm_code = build_proxy_scad(stl, mode="assembly", bbox=bbox)
            cut_code = build_proxy_scad(stl, mode="cutaway", bbox=bbox)

        self.assertIn('import("', asm_code)
        self.assertNotIn("\\", asm_code)
        self.assertIn("difference()", cut_code)
        self.assertNotIn("\\", cut_code)

    def test_stitch_views_creates_1024x1024_grid(self) -> None:
        colors = {
            "iso": (220, 180, 120),
            "front": (180, 220, 160),
            "top": (160, 190, 230),
            "right": (230, 170, 190),
        }
        bbox = BoundingBox(min=(0.0, 0.0, 0.0), max=(80.0, 50.0, 24.0), size=(80.0, 50.0, 24.0))
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tiles: dict[str, Path] = {}
            for view in VIEWS:
                tile_path = tmp_dir / f"{view}.png"
                Image.new("RGB", (512, 512), colors[view]).save(tile_path, format="PNG")
                tiles[view] = tile_path

            out_png = tmp_dir / "grid.png"
            stitch_views(tiles, out_png, bounding_box=bbox, mode="assembly")

            self.assertTrue(out_png.is_file())
            with Image.open(out_png) as grid:
                self.assertEqual(grid.size, (1024, 1024))
                self.assertEqual(grid.mode, "RGB")

    def test_render_multiview_mocked_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            scad = tmp_dir / "part.scad"
            scad.write_text("cube(10);\n", encoding="utf-8")
            work_dir = tmp_dir / "build"
            out_png = work_dir / "grid_cutaway.png"

            def fake_compile(scad_path, stl_path, summary_path=None, defines=None, timeout=30.0):
                _write_minimal_cube_stl(Path(stl_path))
                return CompileResult(
                    ok=True,
                    duration_ms=12.5,
                    stl_path=Path(stl_path),
                    summary={"simple": True},
                    returncode=0,
                    output_bytes=Path(stl_path).stat().st_size,
                )

            def fake_render(scad_path, png_path, view="iso", size=(512, 512), defines=None, timeout=30.0):
                proxy_text = Path(scad_path).read_text(encoding="utf-8")
                self.assertIn("difference()", proxy_text)
                self.assertNotIn("\\", proxy_text)
                Image.new("RGB", size, (200, 200, 200)).save(png_path, format="PNG")
                return RenderResult(True, 5.0, Path(png_path), view, size, returncode=0, output_bytes=1000)

            with (
                mock.patch("cad_jarvis.vision_grid.compile_stl", side_effect=fake_compile),
                mock.patch("cad_jarvis.vision_grid.render_png", side_effect=fake_render),
            ):
                res = render_multiview(scad, out_png, work_dir, mode="cutaway", max_workers=2)

            self.assertTrue(res.ok, res.errors)
            self.assertIsNotNone(res.audit)
            assert res.audit is not None
            self.assertTrue(res.audit.is_watertight)
            self.assertEqual(res.audit.shell_count, 1)
            with Image.open(out_png) as grid:
                self.assertEqual(grid.size, (1024, 1024))


@unittest.skipUnless(_openscad_available(), "Live openscad.com and bench_enclosure.scad not available")
class TestVisionGridLive(unittest.TestCase):
    def test_live_render_multiview_assembly_and_cutaway(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "build"
            for mode in ("assembly", "cutaway"):
                with self.subTest(mode=mode):
                    out_png = work / f"live_{mode}.png"
                    res = render_multiview(BENCH_SCAD, out_png, work, mode=mode, max_workers=2)
                    self.assertTrue(res.ok, res.errors)
                    self.assertIsNotNone(res.audit)
                    assert res.audit is not None
                    self.assertTrue(res.audit.is_watertight)
                    self.assertEqual(res.audit.shell_count, 1)
                    self.assertIsNotNone(res.bounding_box)
                    assert res.bounding_box is not None
                    self.assertEqual(res.bounding_box.size, (80.0, 50.0, 24.0))
                    with Image.open(out_png) as grid:
                        self.assertEqual(grid.size, (1024, 1024))


if __name__ == "__main__":
    unittest.main()
