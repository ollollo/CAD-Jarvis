"""Mock-only unit tests for Stage 6 API resilience, model cascade, and OpenAI-compat provider."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image
from google.genai import types

from cad_jarvis.mcp_server.server import create_server
from cad_jarvis.runtime.agent_loop import CadAgentLoop
from cad_jarvis.runtime.mcp_bridge import McpToolSpec
from cad_jarvis.runtime.openai_compat import OpenAICompatAgentLoop, mcp_tools_to_openai_tools, transcribe_audio_groq
from cad_jarvis.runtime.resilience import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_MAX_STEPS,
    call_with_model_cascade,
    classify_api_error,
    parse_gemini_models,
    parse_max_steps,
)
from cad_jarvis.runtime.server import build_agent_loop


class _FakeApiError(RuntimeError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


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


class _FakeHttpResp:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or json.dumps(self._payload)
        self.headers: dict[str, str] = {}

    def json(self) -> dict:
        return dict(self._payload)


class TestAgentResilience(unittest.TestCase):
    def test_parse_max_steps_and_gemini_models_from_env(self) -> None:
        self.assertEqual(parse_max_steps(env={}), DEFAULT_MAX_STEPS)
        self.assertEqual(parse_max_steps(env={"CAD_JARVIS_MAX_STEPS": "22"}), 22)
        self.assertEqual(parse_max_steps(env={"CAD_JARVIS_MAX_STEPS": "999"}), 30)
        self.assertEqual(parse_max_steps(env={"CAD_JARVIS_MAX_STEPS": "0"}), 1)
        self.assertEqual(parse_max_steps(env={"CAD_JARVIS_MAX_STEPS": "bad"}), DEFAULT_MAX_STEPS)

        self.assertEqual(parse_gemini_models(env={}), [DEFAULT_GEMINI_MODEL])
        self.assertEqual(
            parse_gemini_models(env={"GEMINI_MODELS": "gemini-3.8-flash, gemini-3.5-flash-lite, gemini-3.8-flash"}),
            ["gemini-3.8-flash", "gemini-3.5-flash-lite"],
        )
        self.assertEqual(parse_gemini_models(env={"GEMINI_MODEL": "gemini-3.5-flash"}), ["gemini-3.5-flash"])

    def test_cascade_immediate_fallback_on_limit_zero_and_404(self) -> None:
        self.assertEqual(classify_api_error(_FakeApiError(429, "RESOURCE_EXHAUSTED limit: 0")).action, "fallback")
        self.assertEqual(classify_api_error(_FakeApiError(429, "Quota exceeded PerDay")).action, "fallback")
        self.assertEqual(classify_api_error(_FakeApiError(404, "NOT_FOUND: model removed")).action, "fallback")

        for exc in (
            _FakeApiError(429, "429 RESOURCE_EXHAUSTED: quota limit: 0"),
            _FakeApiError(404, "404 NOT_FOUND: model not found"),
        ):
            with self.subTest(err=str(exc)):
                attempted: list[str] = []
                events: list[dict] = []
                sleeps: list[float] = []

                async def _run():
                    async def _call(m: str):
                        attempted.append(m)
                        if m == "gemini-3.8-flash":
                            raise exc
                        return f"ok:{m}"

                    async def _ev(e: dict):
                        events.append(e)

                    async def _sleep(d: float):
                        sleeps.append(d)

                    return await call_with_model_cascade(
                        ["gemini-3.8-flash", "gemini-3.5-flash-lite"],
                        _call,
                        on_event=_ev,
                        sleep_fn=_sleep,
                    )

                res, used = asyncio.run(_run())
                self.assertEqual(res, "ok:gemini-3.5-flash-lite")
                self.assertEqual(used, "gemini-3.5-flash-lite")
                self.assertEqual(attempted, ["gemini-3.8-flash", "gemini-3.5-flash-lite"])
                self.assertEqual(sleeps, [])
                self.assertEqual([e["type"] for e in events], ["model_switched"])

    def test_backoff_retry_on_transient_per_minute_429_and_agent_loop_promotion(self) -> None:
        sleeps: list[float] = []
        events: list[dict] = []
        calls: list[str] = []

        class _FlakyClient:
            def __init__(self) -> None:
                self.models = self

            def generate_content(self, *, model: str, contents: list, config: object):
                calls.append(model)
                if len(calls) <= 2:
                    raise _FakeApiError(429, "RESOURCE_EXHAUSTED GenerateRequestsPerMinute retryDelay: 2s")
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part.from_text(text="Успех после retry.")]))],
                    function_calls=[],
                    text="Успех после retry.",
                )

        async def _sleep(d: float):
            sleeps.append(d)

        async def _ev(e: dict):
            events.append(e)

        with tempfile.TemporaryDirectory() as tmp:
            bridge = _FakeMcpBridge([], {})
            loop = CadAgentLoop(
                bridge,
                genai_client=_FlakyClient(),
                models=["gemini-3.8-flash", "gemini-3.5-flash-lite"],
                system_prompt="TEST",
                workspace_dir=Path(tmp),
                sleep_fn=_sleep,
            )
            result = asyncio.run(loop.run_turn(text="Сделай куб", on_event=_ev))

        self.assertEqual(result.reply_text, "Успех после retry.")
        self.assertEqual(calls, ["gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.8-flash"])
        self.assertEqual(len(sleeps), 2)
        self.assertEqual([e["type"] for e in events if e["type"] == "retrying"], ["retrying", "retrying"])

    def test_openai_compat_tools_vision_data_uri_and_groq_whisper_stt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp) / "workspace"
            build_dir = ws_dir / "build"
            build_dir.mkdir(parents=True)
            grid_png = build_dir / "grid_assembly.png"
            Image.new("RGB", (32, 32), (10, 40, 90)).save(grid_png, format="PNG")

            mcp_srv = create_server(ws_dir)
            raw_tools = asyncio.run(mcp_srv.list_tools())
            specs = [McpToolSpec(t.name, t.description or "", dict(t.input_schema)) for t in raw_tools]
            oa_tools = mcp_tools_to_openai_tools(specs)
            self.assertEqual(len(oa_tools), 8)
            self.assertEqual(oa_tools[0]["type"], "function")
            self.assertNotIn('"title"', json.dumps(oa_tools))

            bridge = _FakeMcpBridge(
                specs,
                {
                    "render_multiview": {
                        "ok": True,
                        "mode": "assembly",
                        "grid_png": str(grid_png),
                        "stl_path": str(build_dir / "assembly.stl"),
                        "audit": {
                            "is_watertight": True,
                            "volume_cm3": 12.5,
                            "shell_count": 1,
                            "bounding_box": {"min": [0, 0, 0], "max": [20, 20, 20], "size": [20.0, 20.0, 20.0]},
                        },
                    }
                },
            )

            posted: list[dict] = []
            chat_responses = [
                _FakeHttpResp(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {"name": "render_multiview", "arguments": '{"mode": "assembly"}'},
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                ),
                _FakeHttpResp(
                    200,
                    {"choices": [{"message": {"role": "assistant", "content": "Готово, 20x20x20 мм, герметично."}}]},
                ),
            ]

            def fake_post(url: str, **kwargs):
                posted.append({"url": url, **kwargs})
                if "audio/transcriptions" in url:
                    return _FakeHttpResp(200, {"text": "Сделай кубик 20 мм"})
                return chat_responses.pop(0)

            # 1. Without GROQ_API_KEY -> friendly message without traceback
            loop_no_stt = OpenAICompatAgentLoop(
                bridge,
                api_key="test-key",
                groq_api_key="",
                system_prompt="TEST",
                workspace_dir=ws_dir,
                http_post=fake_post,
            )
            no_stt_res = asyncio.run(loop_no_stt.run_turn(audio_bytes=b"OGG_DATA", audio_mime="audio/ogg;codecs=opus"))
            self.assertIn("GROQ_API_KEY", no_stt_res.reply_text)
            self.assertEqual(posted, [])

            # 2. With GROQ_API_KEY -> Whisper STT + tool call + Vision PNG data URI
            loop_with_stt = OpenAICompatAgentLoop(
                bridge,
                api_key="test-key",
                groq_api_key="test-groq-key",
                model="google/gemma-4-31b-it:free",
                system_prompt="TEST",
                workspace_dir=ws_dir,
                http_post=fake_post,
            )
            res = asyncio.run(loop_with_stt.run_turn(audio_bytes=b"OGG_DATA", audio_mime="audio/ogg;codecs=opus"))

        self.assertEqual(res.reply_text, "Готово, 20x20x20 мм, герметично.")
        self.assertTrue(res.model_updated)
        self.assertEqual([t.name for t in res.tool_calls], ["render_multiview"])
        self.assertEqual(len(posted), 3)
        self.assertIn("api.groq.com/openai/v1/audio/transcriptions", posted[0]["url"])
        self.assertEqual(posted[0]["data"]["model"], "whisper-large-v3")
        self.assertEqual(posted[0]["data"]["language"], "ru")

        # Verify 2nd chat request includes data:image/png;base64,... Vision payload
        second_msgs = posted[2]["json"]["messages"]
        img_urls = [
            part["image_url"]["url"]
            for m in second_msgs
            if isinstance(m.get("content"), list)
            for part in m["content"]
            if part.get("type") == "image_url"
        ]
        self.assertEqual(len(img_urls), 1)
        self.assertTrue(img_urls[0].startswith("data:image/png;base64,"))

        # Verify provider selector builds OpenAICompatAgentLoop when LLM_PROVIDER=openai_compat
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "openai_compat", "OPENAI_COMPAT_MODEL": "demo/model"}):
            selected = build_agent_loop(bridge, workspace_dir=Path(tmp))  # type: ignore[arg-type]
            self.assertIsInstance(selected, OpenAICompatAgentLoop)
            self.assertEqual(selected.model, "demo/model")

        # Direct helper smoke check
        transcript = transcribe_audio_groq(
            b"WEBM", "audio/webm;codecs=opus", api_key="k",
            http_post=lambda url, **kw: _FakeHttpResp(200, {"text": "привет"}),
        )
        self.assertEqual(transcript, "привет")


if __name__ == "__main__":
    unittest.main()
