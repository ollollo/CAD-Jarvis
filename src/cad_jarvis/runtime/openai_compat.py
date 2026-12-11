"""Lightweight OpenAI-compatible fallback provider (OpenRouter / Groq + Whisper STT)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
from typing import Any, Callable, Sequence

import requests

from cad_jarvis.runtime.agent_loop import (
    DEFAULT_WORKSPACE_DIR,
    AgentTurnResult,
    EventCallback,
    McpBridgeProtocol,
    ToolTrace,
    _args_preview,
    _clean_json_schema,
    _extract_metrics,
    _read_confined_png,
    load_system_prompt,
    normalize_audio_mime,
)
from cad_jarvis.runtime.mcp_bridge import McpToolSpec
from cad_jarvis.runtime.resilience import SleepFn, call_with_model_cascade, parse_max_steps

DEFAULT_OPENAI_COMPAT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENAI_COMPAT_MODEL = "google/gemma-4-31b-it:free"
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_STT_MODEL = "whisper-large-v3"
MAX_COMPAT_MESSAGES = 30

_MIME_EXT = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/wav": "wav", "audio/x-wav": "wav", "audio/mp4": "mp4", "audio/mpeg": "mp3"}


class HttpApiError(RuntimeError):
    """HTTP error carrying status_code and headers for resilience classification."""

    def __init__(self, status_code: int, message: str, response: Any = None) -> None:
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code
        self.response = response


def mcp_tools_to_openai_tools(mcp_tools: Sequence[McpToolSpec]) -> list[dict[str, Any]]:
    """Convert MCP `tools/list` specs into OpenAI Chat Completions tool definitions."""
    return [
        {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": _clean_json_schema(spec.input_schema or {"type": "object", "properties": {}}),
            },
        }
        for spec in mcp_tools
    ]


def transcribe_audio_groq(
    audio_bytes: bytes,
    audio_mime: str,
    *,
    api_key: str,
    http_post: Callable[..., Any] = requests.post,
    timeout: float = 30.0,
) -> str:
    """Transcribe Push-to-Talk audio via Groq Whisper (`whisper-large-v3`, language=`ru`)."""
    clean_mime = normalize_audio_mime(audio_mime)
    ext = _MIME_EXT.get(clean_mime, "webm")
    resp = http_post(
        GROQ_STT_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": (f"voice.{ext}", audio_bytes, clean_mime)},
        data={"model": GROQ_STT_MODEL, "language": "ru"},
        timeout=timeout,
    )
    if getattr(resp, "status_code", 500) >= 400:
        raise HttpApiError(resp.status_code, getattr(resp, "text", "")[:300], response=resp)
    payload = resp.json()
    text = str(payload.get("text") or "").strip()
    if not text:
        raise RuntimeError("Groq Whisper returned an empty transcription.")
    return text


class OpenAICompatAgentLoop:
    """OpenAI-compatible tool-calling + Vision Loop orchestrator using `requests`."""

    provider = "openai_compat"

    def __init__(
        self,
        mcp_bridge: McpBridgeProtocol,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        groq_api_key: str | None = None,
        system_prompt: str | None = None,
        workspace_dir: Path | None = None,
        max_steps: int | None = None,
        http_post: Callable[..., Any] = requests.post,
        sleep_fn: SleepFn = asyncio.sleep,
        timeout: float = 60.0,
    ) -> None:
        self.mcp = mcp_bridge
        self.base_url = (base_url or os.environ.get("OPENAI_COMPAT_BASE_URL") or DEFAULT_OPENAI_COMPAT_BASE_URL).strip().rstrip("/")
        self._api_key = (api_key if api_key is not None else (os.environ.get("OPENAI_COMPAT_API_KEY") or "")).strip()
        raw_model = (model or os.environ.get("OPENAI_COMPAT_MODEL") or DEFAULT_OPENAI_COMPAT_MODEL).strip()
        self.models = [m.strip() for m in raw_model.split(",") if m.strip()] or [DEFAULT_OPENAI_COMPAT_MODEL]
        self.model = self.models[0]
        self._groq_api_key = (groq_api_key if groq_api_key is not None else (os.environ.get("GROQ_API_KEY") or "")).strip()
        self.system_prompt = system_prompt if system_prompt is not None else load_system_prompt()
        self.workspace_dir = (workspace_dir or DEFAULT_WORKSPACE_DIR).resolve()
        self.max_steps = parse_max_steps(max_steps)
        self._http_post = http_post
        self._sleep_fn = sleep_fn
        self._timeout = float(timeout)
        self.messages: list[dict[str, Any]] = []
        self._openai_tools: list[dict[str, Any]] | None = None
        self.latest_metrics: dict[str, Any] | None = None

    async def _ensure_tools(self) -> list[dict[str, Any]]:
        if self._openai_tools is None:
            self._openai_tools = mcp_tools_to_openai_tools(await self.mcp.list_tools())
        return self._openai_tools

    async def _emit(self, callback: EventCallback | None, event: dict[str, Any]) -> None:
        if callback is not None:
            await callback(event)

    def _post_chat(self, model_name: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        if not self._api_key:
            raise RuntimeError("OPENAI_COMPAT_API_KEY is not set in environment or local .env.")
        body: dict[str, Any] = {
            "model": model_name,
            "messages": [{"role": "system", "content": self.system_prompt}, *messages],
            "temperature": 0.2,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        resp = self._http_post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
            json=body,
            timeout=self._timeout,
        )
        if getattr(resp, "status_code", 500) >= 400:
            raise HttpApiError(resp.status_code, getattr(resp, "text", "")[:300], response=resp)
        return dict(resp.json())

    async def run_turn(
        self,
        *,
        text: str | None = None,
        audio_bytes: bytes | None = None,
        audio_mime: str = "audio/webm",
        on_event: EventCallback | None = None,
    ) -> AgentTurnResult:
        """Execute a turn over OpenAI-compatible Chat Completions (+ optional Groq Whisper STT)."""
        user_text = (text or "").strip()
        if audio_bytes:
            if not self._groq_api_key:
                return AgentTurnResult(
                    reply_text=(
                        "Голосовой ввод в режиме openai_compat требует GROQ_API_KEY (Groq Whisper STT). "
                        "Введите задачу текстом в чат или добавьте GROQ_API_KEY в .env."
                    ),
                    metrics=self.latest_metrics,
                )
            await self._emit(on_event, {"type": "thinking", "detail": "transcribing voice (Groq Whisper)"})
            transcript = await asyncio.to_thread(
                transcribe_audio_groq,
                audio_bytes,
                audio_mime,
                api_key=self._groq_api_key,
                http_post=self._http_post,
                timeout=30.0,
            )
            user_text = f"{user_text}\n{transcript}".strip() if user_text else transcript

        if not user_text:
            raise ValueError("Either non-empty text or audio_bytes is required.")

        self.messages.append({"role": "user", "content": user_text})
        tools = await self._ensure_tools()
        traces: list[ToolTrace] = []
        model_updated = False
        latest_stl: str | None = None
        final_text = ""

        for step in range(self.max_steps):
            await self._emit(on_event, {"type": "thinking", "detail": f"step {step + 1}/{self.max_steps} ({self.model})"})
            snapshot = list(self.messages)

            async def _invoke(model_name: str) -> dict[str, Any]:
                return await asyncio.to_thread(self._post_chat, model_name, snapshot, tools)

            data, used_model = await call_with_model_cascade(
                self.models, _invoke, on_event=on_event, sleep_fn=self._sleep_fn
            )
            self.model = used_model
            choices = data.get("choices") or []
            msg = choices[0].get("message") if choices else {}
            tool_calls = msg.get("tool_calls") or []
            assistant_entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
            if tool_calls:
                assistant_entry["tool_calls"] = tool_calls
            self.messages.append(assistant_entry)

            if not tool_calls:
                final_text = str(msg.get("content") or "").strip()
                break

            vision_images: list[tuple[str, str]] = []
            for tc in tool_calls:
                tc_id = str(tc.get("id") or f"call_{step}")
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    args = {}

                result = await self.mcp.call_tool(name, args)
                ok = bool(result.get("ok", False))
                preview = _args_preview(args)
                traces.append(ToolTrace(name=name, args_preview=preview, ok=ok))
                await self._emit(on_event, {"type": "tool_call", "name": name, "args_preview": preview, "ok": ok})

                metrics = _extract_metrics(result)
                if metrics:
                    self.latest_metrics = {**(self.latest_metrics or {}), **metrics}
                if ok and name in ("check_printability", "render_multiview", "export_manufacturing"):
                    model_updated = True
                    if isinstance(result.get("stl_path"), str):
                        latest_stl = result["stl_path"]
                    elif isinstance(result.get("output_path"), str) and result["output_path"].endswith(".stl"):
                        latest_stl = result["output_path"]
                    await self._emit(on_event, {"type": "model_updated", "metrics": self.latest_metrics})

                clean_resp = {k: v for k, v in result.items() if k != "grid_png_base64"}
                self.messages.append(
                    {"role": "tool", "tool_call_id": tc_id, "name": name, "content": json.dumps(clean_resp, ensure_ascii=False)}
                )
                if name == "render_multiview" and ok and isinstance(result.get("grid_png"), str):
                    png_bytes = _read_confined_png(result["grid_png"], self.workspace_dir)
                    if png_bytes:
                        b64_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
                        vision_images.append((str(result.get("mode") or "assembly"), b64_uri))

            for mode, data_uri in vision_images:
                self.messages.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"Визуальный контроль 4 ракурсов ({mode}). Проверь геометрию."},
                            {"type": "image_url", "image_url": {"url": data_uri}},
                        ],
                    }
                )
        else:
            final_text = f"Достигнут лимит шагов агента ({self.max_steps}). Уточните задачу или проверьте состояние модели."

        if len(self.messages) > MAX_COMPAT_MESSAGES:
            self.messages = self.messages[-MAX_COMPAT_MESSAGES:]
        return AgentTurnResult(final_text or "Готово.", traces, self.latest_metrics, model_updated, latest_stl)
