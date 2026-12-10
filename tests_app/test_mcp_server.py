"""Unit and stdio JSON-RPC integration tests for `cad_jarvis.mcp_server.server`."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

from cad_jarvis.mcp_server.server import SERVER_INFO, create_server
from cad_jarvis.mesh_audit import BoundingBox, audit_binary_stl
from cad_jarvis.scad_runner import CompileResult
from cad_jarvis.vision_grid import VisionGridResult
from cad_jarvis.workspace_store import WorkspaceStore

EXPECTED_TOOLS = {
    "get_project_state",
    "update_params",
    "write_part_module",
    "write_assembly",
    "render_multiview",
    "check_printability",
    "rollback_step",
    "export_manufacturing",
}


def _write_cube_stl(path: Path) -> Path:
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
        chunks.append(struct.pack("<12fH", 0, 0, 0, *verts[a], *verts[b], *verts[c], 0))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(chunks))
    return path


def _call_json(server, name: str, args: dict | None = None) -> dict:
    res = asyncio.run(server.call_tool(name, args or {}))
    if getattr(res, "structured_content", None) is not None:
        return dict(res.structured_content)
    return json.loads(res.content[0].text)


class TestMcpServerTools(unittest.TestCase):
    def test_tool_inventory_and_json_schemas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server = create_server(Path(tmp) / "workspace")
            tools = asyncio.run(server.list_tools())

        by_name = {t.name: t for t in tools}
        self.assertEqual(set(by_name.keys()), EXPECTED_TOOLS)
        self.assertEqual(len(tools), 8)

        self.assertEqual(
            by_name["write_part_module"].input_schema["properties"]["filename"]["pattern"],
            r"^[a-z0-9_]+\.scad$",
        )
        self.assertEqual(by_name["write_assembly"].input_schema["properties"]["code"]["minLength"], 1)
        self.assertEqual(
            by_name["render_multiview"].input_schema["properties"]["mode"]["enum"],
            ["assembly", "cutaway"],
        )
        self.assertEqual(
            by_name["export_manufacturing"].input_schema["properties"]["format"]["enum"],
            ["stl", "3mf"],
        )
        self.assertEqual(by_name["rollback_step"].input_schema["properties"]["steps"]["minimum"], 1)

    def test_workspace_tools_state_update_write_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            WorkspaceStore(ws_dir).init_workspace()
            server = create_server(ws_dir)

            state0 = _call_json(server, "get_project_state")
            self.assertTrue(state0["ok"])
            self.assertIn("length = 80;", state0["params_text"])
            self.assertEqual(state0["parts"], [])

            upd = _call_json(server, "update_params", {"updates": {"length": 105, "wall": 2.8}})
            self.assertTrue(upd["ok"])
            self.assertEqual(upd["updated_keys"], ["length", "wall"])

            bad_upd = _call_json(server, "update_params", {"updates": {"tag": "bad; cube(1);"}})
            self.assertFalse(bad_upd["ok"])

            part_ok = _call_json(
                server,
                "write_part_module",
                {"filename": "bracket_base.scad", "code": "module bracket_base() { cube(10); }\n"},
            )
            self.assertTrue(part_ok["ok"])
            self.assertEqual(part_ok["warnings"], [])

            # Path traversal rejected at Pydantic schema validation layer
            with self.assertRaises(ToolError):
                asyncio.run(
                    server.call_tool("write_part_module", {"filename": "../escape.scad", "code": "cube(1);"})
                )

            asm_code = "include <BOSL2/std.scad>\ninclude <params.scad>\nuse <parts/bracket_base.scad>\nbracket_base();\n"
            asm_ok = _call_json(server, "write_assembly", {"code": asm_code})
            self.assertTrue(asm_ok["ok"])
            self.assertEqual(asm_ok["bytes_written"], len(asm_code.encode("utf-8")))
            self.assertEqual(asm_ok["warnings"], [])
            self.assertEqual(_call_json(server, "get_project_state")["assembly_text"], asm_code)

            # Empty assembly rejected by Pydantic minLength=1; whitespace rejected by WorkspaceStore
            with self.assertRaises(ToolError):
                asyncio.run(server.call_tool("write_assembly", {"code": ""}))
            asm_blank = _call_json(server, "write_assembly", {"code": "   \n"})
            self.assertFalse(asm_blank["ok"])

            rb = _call_json(server, "rollback_step", {"steps": 2})
            self.assertTrue(rb["ok"])
            state_after = _call_json(server, "get_project_state")
            self.assertEqual(state_after["parts"], [])
            self.assertEqual(state_after["assembly_text"], state0["assembly_text"])

    def test_mocked_printability_multiview_and_manufacturing_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            WorkspaceStore(ws_dir).init_workspace()
            server = create_server(ws_dir)

            def fake_compile(scad_path, stl_path, summary_path=None, defines=None, timeout=30.0):
                _write_cube_stl(Path(stl_path))
                return CompileResult(
                    ok=True,
                    duration_ms=11.0,
                    stl_path=Path(stl_path),
                    summary={"simple": True},
                    returncode=0,
                    output_bytes=Path(stl_path).stat().st_size,
                )

            with mock.patch("cad_jarvis.mcp_server.server.compile_stl", side_effect=fake_compile) as m_comp:
                chk = _call_json(server, "check_printability")
                self.assertTrue(chk["ok"])
                self.assertTrue(chk["is_watertight"])
                self.assertAlmostEqual(chk["volume_cm3"], 1.0, places=4)
                self.assertEqual(chk["shell_count"], 1)
                self.assertEqual(chk["boundary_edges"], 0)
                self.assertEqual(chk["non_manifold_edges"], 0)

                exp_stl = _call_json(server, "export_manufacturing", {"format": "stl"})
                self.assertTrue(exp_stl["ok"])
                self.assertEqual(exp_stl["fn"], 64)
                self.assertEqual(m_comp.call_args_list[-1].kwargs["defines"], {"$fn": 64})
                self.assertTrue(exp_stl["audit"]["is_watertight"])

            with mock.patch(
                "cad_jarvis.mcp_server.server._compile_3mf",
                return_value={"ok": True, "duration_ms": 20.0, "output_bytes": 4096, "summary": {"simple": True}, "warnings": [], "errors": []},
            ):
                exp_3mf = _call_json(server, "export_manufacturing", {"format": "3mf"})
                self.assertTrue(exp_3mf["ok"])
                self.assertEqual(exp_3mf["format"], "3mf")
                self.assertEqual(exp_3mf["fn"], 64)

            def fake_mv(scad_path, output_png, work_dir, mode="assembly", defines=None, timeout=30.0, max_workers=2):
                out_p = Path(output_png)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (1024, 1024), (240, 240, 240)).save(out_p, format="PNG")
                stl_p = _write_cube_stl(Path(work_dir) / "assembly.stl")
                audit = audit_binary_stl(stl_p, summary={"simple": True})
                return VisionGridResult(
                    ok=True,
                    grid_png=out_p,
                    stl_path=stl_p,
                    mode=mode,
                    compile_ms=10.0,
                    render_ms=20.0,
                    stitch_ms=5.0,
                    total_ms=35.0,
                    bounding_box=BoundingBox((0, 0, 0), (10, 10, 10), (10, 10, 10)),
                    audit=audit,
                )

            with mock.patch("cad_jarvis.mcp_server.server.core_render_multiview", side_effect=fake_mv):
                mv = _call_json(server, "render_multiview", {"mode": "cutaway", "include_base64": True})
                self.assertTrue(mv["ok"])
                self.assertEqual(mv["mode"], "cutaway")
                self.assertEqual(mv["bounding_box"]["size"], [10, 10, 10])
                decoded = base64.b64decode(mv["grid_png_base64"])
                self.assertTrue(decoded.startswith(b"\x89PNG\r\n\x1a\n"))


class TestMcpStdioIntegration(unittest.TestCase):
    def test_stdio_subprocess_jsonrpc_initialize_and_tools_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            WorkspaceStore(ws_dir).init_workspace()
            env = dict(os.environ)
            env["CAD_JARVIS_WORKSPACE"] = str(ws_dir)

            with subprocess.Popen(
                [sys.executable, "-m", "cad_jarvis.mcp_server.server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                env=env,
            ) as proc:
                assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

                def send(msg: dict) -> None:
                    proc.stdin.write(json.dumps(msg) + "\n")
                    proc.stdin.flush()

                try:
                    send(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {
                                "protocolVersion": "2024-11-05",
                                "capabilities": {},
                                "clientInfo": {"name": "unittest-client", "version": "1.0"},
                            },
                        }
                    )
                    init_resp = json.loads(proc.stdout.readline())

                    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                    send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
                    list_resp = json.loads(proc.stdout.readline())

                    send(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "get_project_state", "arguments": {}},
                        }
                    )
                    call_resp = json.loads(proc.stdout.readline())
                finally:
                    proc.stdin.close()
                    stderr = proc.stderr.read()
                    proc.wait(timeout=15)
                returncode = proc.returncode

        self.assertEqual(returncode, 0, f"Unexpected stderr:\n{stderr}")
        self.assertEqual(stderr.strip(), "", f"Expected clean stderr, got:\n{stderr}")

        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], SERVER_INFO["name"])
        self.assertEqual(init_resp["result"]["serverInfo"]["version"], SERVER_INFO["version"])

        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertEqual(tool_names, EXPECTED_TOOLS)

        self.assertEqual(call_resp["id"], 3)
        self.assertFalse(call_resp["result"].get("isError", False))
        state_payload = call_resp["result"]["structuredContent"]
        self.assertTrue(state_payload["ok"])
        self.assertIn("length = 80;", state_payload["params_text"])


if __name__ == "__main__":
    unittest.main()
