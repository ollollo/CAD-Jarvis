"""Unit tests for confined workspace storage and snapshot rollback (`cad_jarvis.workspace_store`)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cad_jarvis.workspace_store import MAX_SNAPSHOTS, WorkspaceStore


class TestWorkspaceStore(unittest.TestCase):
    def test_init_and_get_state_with_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkspaceStore(Path(tmp) / "workspace")
            state = store.init_workspace()
            self.assertIn("length = 80;", state.params_text)
            self.assertIn("include <params.scad>", state.assembly_text)
            self.assertEqual(state.parts, [])
            self.assertIsNone(state.summary)

            summary_file = store.build_dir / "summary.json"
            summary_file.write_text(json.dumps({"geometry": {"simple": True}}), encoding="utf-8")
            refreshed = store.get_state()
            self.assertIsNotNone(refreshed.summary)
            assert refreshed.summary is not None
            self.assertTrue(refreshed.summary["geometry"]["simple"])

    def test_path_traversal_and_invalid_part_names_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            store = WorkspaceStore(root)
            store.init_workspace()

            for bad_name in ("../secret.txt", "..\\secret.scad", "sub/part.scad", "Upper.scad", "bad-name.scad", "part.txt"):
                with self.subTest(bad_name=bad_name):
                    with self.assertRaises(ValueError):
                        store.write_part(bad_name, "cube(10);")

            with self.assertRaises(ValueError):
                store._resolve_inside("../secret.txt")
            with self.assertRaises(ValueError):
                store._resolve_inside(Path(tmp).resolve() / "outside.scad")
            self.assertFalse((Path(tmp) / "secret.txt").exists())

    def test_update_params_preserves_comments_and_blocks_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkspaceStore(Path(tmp) / "workspace")
            store.init_workspace()
            store.params_path.write_text(
                "// Top header comment\n"
                "length = 80; // main length in mm\n"
                "enable_ribs = false; // toggle ribs\n"
                'label = "v1"; // part tag\n',
                encoding="utf-8",
            )

            store.update_params({"length": 120.5, "enable_ribs": True, "label": "v2_rev", "wall": 3.2})
            updated = store.params_path.read_text(encoding="utf-8")
            self.assertIn("// Top header comment", updated)
            self.assertIn("length = 120.5; // main length in mm", updated)
            self.assertIn("enable_ribs = true; // toggle ribs", updated)
            self.assertIn('label = "v2_rev"; // part tag', updated)
            self.assertIn("wall = 3.2;", updated)
            self.assertEqual(store.get_state().snapshot_count, 1)

            for bad_val in ("10; cube(1);", "a{b}", "x}y", 'a"b', "line1\nline2", "x//comment"):
                with self.subTest(bad_val=bad_val):
                    with self.assertRaises(ValueError):
                        store.update_params({"label": bad_val})
            with self.assertRaises(ValueError):
                store.update_params({"bad;name": 10})
            # Failed validations must not create extra snapshots or alter params.scad
            self.assertEqual(store.get_state().snapshot_count, 1)
            self.assertEqual(store.params_path.read_text(encoding="utf-8"), updated)

    def test_snapshot_and_rollback_steps_1_and_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkspaceStore(Path(tmp) / "workspace")
            store.init_workspace()
            initial_params = store.params_path.read_text(encoding="utf-8")

            store.update_params({"length": 90})
            after_step1 = store.params_path.read_text(encoding="utf-8")
            store.write_part("lid_top.scad", "module lid_top() { cube(10); }\n")
            store.update_params({"length": 110})

            self.assertEqual(store.get_state().parts, ["lid_top.scad"])
            self.assertIn("length = 110;", store.get_state().params_text)

            # Rollback 1 step: undo length=110 -> back to length=90 with lid_top.scad present
            store.rollback(steps=1)
            st1 = store.get_state()
            self.assertEqual(st1.params_text, after_step1)
            self.assertEqual(st1.parts, ["lid_top.scad"])

            # Re-apply edit and rollback 2 steps to initial state (lid_top.scad removed too)
            store.rollback(steps=2)
            st0 = store.get_state()
            self.assertEqual(st0.params_text, initial_params)
            self.assertEqual(st0.parts, [])
            self.assertEqual(st0.snapshot_count, 0)

    def test_ring_buffer_caps_snapshots_at_max(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkspaceStore(Path(tmp) / "workspace")
            store.init_workspace()
            for idx in range(MAX_SNAPSHOTS + 7):
                store.create_snapshot(f"iter_{idx}")

            snaps = sorted(store.snapshots_dir.glob("*.json"))
            self.assertEqual(len(snaps), MAX_SNAPSHOTS)
            first_payload = json.loads(snaps[0].read_text(encoding="utf-8"))
            last_payload = json.loads(snaps[-1].read_text(encoding="utf-8"))
            self.assertEqual(first_payload["reason"], "iter_7")
            self.assertEqual(last_payload["reason"], f"iter_{MAX_SNAPSHOTS + 6}")

    def test_write_assembly_snapshots_validates_and_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkspaceStore(Path(tmp) / "workspace")
            store.init_workspace()
            original_assembly = store.assembly_path.read_text(encoding="utf-8")

            with self.assertRaises(ValueError):
                store.write_assembly("   \n\t ")
            self.assertEqual(store.get_state().snapshot_count, 0)

            new_code = "include <BOSL2/std.scad>\ninclude <params.scad>\nuse <parts/lid.scad>\nlid();\n"
            written = store.write_assembly(new_code)
            self.assertEqual(written, store.assembly_path)
            self.assertEqual(store.get_state().assembly_text, new_code)
            self.assertEqual(store.get_state().snapshot_count, 1)

            store.rollback(steps=1)
            self.assertEqual(store.get_state().assembly_text, original_assembly)
            self.assertEqual(store.get_state().snapshot_count, 0)


if __name__ == "__main__":
    unittest.main()
