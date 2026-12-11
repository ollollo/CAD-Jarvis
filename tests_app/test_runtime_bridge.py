"""Unit and local integration tests for CAD-Jarvis autonomous runtime (Contours B & D)."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.request import urlopen

from PIL import Image
import websockets
from google.genai import types

from cad_jarvis.mcp_server.server import create_server
from cad_jarvis.runtime.agent_loop import CadAgentLoop, load_local_dotenv, mcp_tools_to_genai_tools, normalize_audio_mime
from cad_jarvis.runtime.mcp_bridge import McpStdioBridge, McpToolSpec
from cad_jarvis.runtime.server import _make_http_handler, handle_ws_message, run_runtime_server
from cad_jarvis.workspace_store import WorkspaceStore


class _FakeMcpBridge:
    def __init__(self, tools: list[McpToolSpec], responses: dict[str, dict]) -> None:
        self._tools = tools
        self._responses = responses
        self.calls: list[tuple[str, dict]] = []

    async def list_tools(self) -> list[McpToolSpec]:
        return list(self._tools)

    async def call_tool(self, name: str, arguments: dict | None = None, *, timeout: float | None = None) -> dict:
        args = dict(arguments or {})
        self.calls.append((name, args))
        return dict(self._responses.get(name, {"ok": True}))


class _FakeGenaiClient:
    def __init__(self, scripted_responses: list[Any]) -> None:
        self._scripted = list(scripted_responses)
        self.recorded_calls: list[dict[str, Any]] = []
        self.models = self

    def generate_content(self, *, model: str, contents: list[Any], config: Any) -> Any:
        self.recorded_calls.append({"model": model, "contents": list(contents), "config": config})
        return self._scripted.pop(0)


class TestRuntimeBridge(unittest.TestCase):
    def test_mcp_tools_to_genai_declarations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mcp_srv = create_server(Path(tmp) / "workspace")
            raw_tools = asyncio.run(mcp_srv.list_tools())

        specs = [
            McpToolSpec(name=t.name, description=t.description or "", input_schema=dict(t.input_schema))
            for t in raw_tools
        ]
        genai_tools = mcp_tools_to_genai_tools(specs)
        self.assertEqual(len(genai_tools), 1)
        decls = genai_tools[0].function_declarations or []
        self.assertEqual(len(decls), 8)
        by_name = {d.name: d for d in decls}
        self.assertIn("write_assembly", by_name)
        self.assertIn("render_multiview", by_name)
        schema_str = json.dumps(by_name["write_part_module"].parameters_json_schema)
        self.assertNotIn('"title"', schema_str)
        self.assertIn("^[a-z0-9_]+\\\\.scad$", schema_str)

    def test_agent_loop_text_and_vision_loop_attaches_png_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            build_dir = ws_dir / "build"
            build_dir.mkdir(parents=True, exist_ok=True)
            grid_png = build_dir / "grid_assembly.png"
            Image.new("RGB", (64, 64), (30, 80, 120)).save(grid_png, format="PNG")
            expected_png_bytes = grid_png.read_bytes()

            tools = [
                McpToolSpec("check_printability", "Audit STL", {"type": "object", "properties": {}}),
                McpToolSpec(
                    "render_multiview",
                    "Render 4 views",
                    {"type": "object", "properties": {"mode": {"type": "string", "enum": ["assembly", "cutaway"]}}},
                ),
            ]
            bridge = _FakeMcpBridge(
                tools,
                {
                    "check_printability": {
                        "ok": True,
                        "stl_path": str(build_dir / "assembly.stl"),
                        "is_watertight": True,
                        "volume_cm3": 4.92,
                        "shell_count": 1,
                        "boundary_edges": 0,
                        "non_manifold_edges": 0,
                        "bounding_box": {"min": [0, -10, 0], "max": [40, 10, 40], "size": [40.0, 20.0, 40.0]},
                    },
                    "render_multiview": {
                        "ok": True,
                        "mode": "assembly",
                        "grid_png": str(grid_png),
                        "stl_path": str(build_dir / "assembly.stl"),
                        "bounding_box": {"min": [0, -10, 0], "max": [40, 10, 40], "size": [40.0, 20.0, 40.0]},
                    },
                },
            )

            fc1 = SimpleNamespace(name="check_printability", args={})
            fc2 = SimpleNamespace(name="render_multiview", args={"mode": "assembly"})
            resp1 = SimpleNamespace(
                candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part.from_text(text="call")]))],
                function_calls=[fc1, fc2],
                text="",
            )
            resp2 = SimpleNamespace(
                candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part.from_text(text="Готово, 40x20x40 мм.")]))],
                function_calls=[],
                text="Готово, 40x20x40 мм.",
            )
            fake_client = _FakeGenaiClient([resp1, resp2])
            events: list[dict[str, Any]] = []

            async def _on_event(ev: dict[str, Any]) -> None:
                events.append(ev)

            loop = CadAgentLoop(
                bridge,
                genai_client=fake_client,
                model="gemini-2.5-flash",
                system_prompt="TEST PROMPT",
                workspace_dir=ws_dir,
            )
            result = asyncio.run(loop.run_turn(text="Проверь модель", on_event=_on_event))

        self.assertEqual(result.reply_text, "Готово, 40x20x40 мм.")
        self.assertTrue(result.model_updated)
        self.assertEqual([tc.name for tc in result.tool_calls], ["check_printability", "render_multiview"])
        self.assertIsNotNone(result.metrics)
        assert result.metrics is not None
        self.assertTrue(result.metrics["is_watertight"])
        self.assertEqual(result.metrics["volume_cm3"], 4.92)

        # Verify Vision Loop attached real PNG bytes in the 2nd Gemini request
        self.assertEqual(len(fake_client.recorded_calls), 2)
        second_contents = fake_client.recorded_calls[1]["contents"]
        tool_turn = second_contents[-1]
        png_parts = [
            p for p in tool_turn.parts
            if getattr(p, "inline_data", None) is not None and p.inline_data.mime_type == "image/png"
        ]
        self.assertEqual(len(png_parts), 1)
        self.assertEqual(png_parts[0].inline_data.data, expected_png_bytes)
        self.assertTrue(any(e["type"] == "model_updated" for e in events))

    def test_ws_message_protocol_text_audio_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            bridge = _FakeMcpBridge([], {})
            resp_text = SimpleNamespace(
                candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part.from_text(text="Принято.")]))],
                function_calls=[],
                text="Принято.",
            )
            resp_audio = SimpleNamespace(
                candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part.from_text(text="Голос распознан.")]))],
                function_calls=[],
                text="Голос распознан.",
            )
            fake_client = _FakeGenaiClient([resp_text, resp_audio])
            loop = CadAgentLoop(bridge, genai_client=fake_client, system_prompt="TEST", workspace_dir=ws_dir)

            async def _run_protocol() -> list[dict[str, Any]]:
                sent: list[dict[str, Any]] = []

                async def _send(ev: dict[str, Any]) -> None:
                    sent.append(ev)

                await handle_ws_message("{bad json", loop, _send)
                await handle_ws_message(json.dumps({"type": "unknown"}), loop, _send)
                await handle_ws_message(json.dumps({"type": "text", "text": "   "}), loop, _send)
                await handle_ws_message(json.dumps({"type": "audio", "mime": "text/plain", "data_b64": "AAAA"}), loop, _send)
                await handle_ws_message(json.dumps({"type": "audio", "mime": "audio/webm", "data_b64": "!!!"}), loop, _send)
                await handle_ws_message(json.dumps({"type": "text", "text": "Сделай куб 20 мм"}), loop, _send)
                audio_b64 = base64.b64encode(b"WEBM_MOCK_AUDIO_BYTES").decode("ascii")
                await handle_ws_message(json.dumps({"type": "audio", "mime": "audio/webm", "data_b64": audio_b64}), loop, _send)
                return sent

            events = asyncio.run(_run_protocol())

        errors = [e for e in events if e["type"] == "error"]
        replies = [e for e in events if e["type"] == "reply"]
        self.assertEqual(len(errors), 5)
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]["text"], "Принято.")
        self.assertEqual(replies[1]["text"], "Голос распознан.")
        # Verify audio bytes reached Gemini as multimodal inline_data
        audio_turn = fake_client.recorded_calls[1]["contents"][-1]
        self.assertEqual(audio_turn.parts[0].inline_data.mime_type, "audio/webm")
        self.assertEqual(audio_turn.parts[0].inline_data.data, b"WEBM_MOCK_AUDIO_BYTES")

    def test_http_viewer_serves_html_config_and_stl_with_no_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            build_dir = ws_dir / "build"
            build_dir.mkdir(parents=True)
            stl_bytes = b"header".ljust(84, b"\x00")
            (build_dir / "assembly.stl").write_bytes(stl_bytes)
            html_file = Path(tmp) / "index.html"
            html_file.write_text("<html><body>CAD-Jarvis HUD</body></html>", encoding="utf-8")

            handler_cls = _make_http_handler(
                viewer_html=html_file,
                workspace_dir=ws_dir,
                ws_port=8766,
                metrics_getter=lambda: {"is_watertight": True},
            )
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r_html:
                    self.assertEqual(r_html.status, 200)
                    self.assertEqual(r_html.headers.get("Cache-Control"), "no-store")
                    self.assertIn(b"CAD-Jarvis HUD", r_html.read())
                with urlopen(f"http://127.0.0.1:{port}/config.json", timeout=5) as r_cfg:
                    cfg = json.loads(r_cfg.read().decode("utf-8"))
                    self.assertEqual(cfg["ws_port"], 8766)
                    self.assertTrue(cfg["metrics"]["is_watertight"])
                with urlopen(f"http://127.0.0.1:{port}/model.stl", timeout=5) as r_stl:
                    self.assertEqual(r_stl.status, 200)
                    self.assertEqual(r_stl.headers.get("Cache-Control"), "no-store")
                    self.assertEqual(r_stl.read(), stl_bytes)
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_mcp_stdio_bridge_live_list_and_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            WorkspaceStore(ws_dir).init_workspace()

            async def _probe() -> tuple[list[McpToolSpec], dict]:
                async with McpStdioBridge(workspace_dir=ws_dir) as bridge:
                    tools = await bridge.list_tools()
                    state = await bridge.call_tool("get_project_state")
                    return tools, state

            tools, state = asyncio.run(_probe())

        self.assertEqual(len(tools), 8)
        self.assertTrue(state["ok"])
        self.assertIn("length = 80;", state["params_text"])

    def test_firefox_audio_mime_normalization_and_bom_dotenv(self) -> None:
        self.assertEqual(normalize_audio_mime("audio/ogg;codecs=opus"), "audio/ogg")
        self.assertEqual(normalize_audio_mime("audio/webm;codecs=opus"), "audio/webm")
        self.assertEqual(normalize_audio_mime("AUDIO/OGG; codecs=opus"), "audio/ogg")

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_bytes(
                b"\xef\xbb\xbfCAD_JARVIS_TEST_BOM_PORT=9999 # inline comment\n"
                b'export CAD_JARVIS_TEST_MODEL="gemini-2.5-flash"\n'
            )
            import os

            os.environ.pop("CAD_JARVIS_TEST_BOM_PORT", None)
            os.environ.pop("CAD_JARVIS_TEST_MODEL", None)
            try:
                load_local_dotenv(env_file)
                self.assertEqual(os.environ.get("CAD_JARVIS_TEST_BOM_PORT"), "9999")
                self.assertEqual(os.environ.get("CAD_JARVIS_TEST_MODEL"), "gemini-2.5-flash")
            finally:
                os.environ.pop("CAD_JARVIS_TEST_BOM_PORT", None)
                os.environ.pop("CAD_JARVIS_TEST_MODEL", None)

    def test_live_runtime_server_http_and_websocket_handshake_on_ephemeral_ports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            WorkspaceStore(ws_dir).init_workspace()
            html_file = Path(tmp) / "index.html"
            html_file.write_text("<html><body>Live Smoke HUD</body></html>", encoding="utf-8")

            resp_audio = SimpleNamespace(
                candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part.from_text(text="Ок, Firefox OGG принят.")]))],
                function_calls=[],
                text="Ок, Firefox OGG принят.",
            )
            fake_client = _FakeGenaiClient([resp_audio])

            async def _run_smoke() -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
                stop_event = asyncio.Event()
                ready_event = asyncio.Event()
                ports: dict[str, int] = {}

                def _on_ready(h_port: int, w_port: int) -> None:
                    ports["http"] = h_port
                    ports["ws"] = w_port
                    ready_event.set()

                srv_task = asyncio.create_task(
                    run_runtime_server(
                        http_port=0,
                        ws_port=0,
                        workspace_dir=ws_dir,
                        viewer_html=html_file,
                        stop_event=stop_event,
                        on_ready=_on_ready,
                        genai_client=fake_client,
                    )
                )
                try:
                    await asyncio.wait_for(ready_event.wait(), timeout=20.0)
                    h_port, w_port = ports["http"], ports["ws"]

                    def _fetch_http() -> tuple[int, dict[str, Any]]:
                        with urlopen(f"http://127.0.0.1:{h_port}/", timeout=5) as r1:
                            status = r1.status
                            body = r1.read()
                            self.assertIn(b"Live Smoke HUD", body)
                        with urlopen(f"http://127.0.0.1:{h_port}/config.json", timeout=5) as r2:
                            cfg = json.loads(r2.read().decode("utf-8"))
                        return status, cfg

                    http_status, cfg = await asyncio.to_thread(_fetch_http)

                    ws_events: list[dict[str, Any]] = []
                    async with websockets.connect(
                        f"ws://127.0.0.1:{w_port}",
                        origin=f"http://127.0.0.1:{h_port}",
                        open_timeout=5,
                    ) as client_ws:
                        payload = {
                            "type": "audio",
                            "mime": "audio/ogg;codecs=opus",
                            "data_b64": base64.b64encode(b"OGG_OPUS_FIREFOX").decode("ascii"),
                        }
                        await client_ws.send(json.dumps(payload))
                        for _ in range(5):
                            raw = await asyncio.wait_for(client_ws.recv(), timeout=10.0)
                            ev = json.loads(raw)
                            ws_events.append(ev)
                            if ev.get("type") in ("reply", "error"):
                                break
                    return http_status, cfg, ws_events
                finally:
                    stop_event.set()
                    await asyncio.wait_for(srv_task, timeout=15.0)

            http_status, cfg, ws_events = asyncio.run(_run_smoke())

        self.assertEqual(http_status, 200)
        self.assertGreater(cfg["ws_port"], 0)
        replies = [e for e in ws_events if e["type"] == "reply"]
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["text"], "Ок, Firefox OGG принят.")
        sent_part = fake_client.recorded_calls[0]["contents"][-1].parts[0]
        self.assertEqual(sent_part.inline_data.mime_type, "audio/ogg")


if __name__ == "__main__":
    unittest.main()
