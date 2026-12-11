"""Multimodal Gemini + MCP tool/Vision Loop orchestrator (Contour B)."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol, Sequence

from google import genai
from google.genai import types

from cad_jarvis.runtime.mcp_bridge import McpToolSpec
from cad_jarvis.runtime.resilience import (
    DEFAULT_GEMINI_MODEL,
    SleepFn,
    call_with_model_cascade,
    parse_gemini_models,
    parse_max_steps,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PROMPT_PATH = _REPO_ROOT / "prompts" / "cad_system.md"
DEFAULT_WORKSPACE_DIR = _REPO_ROOT / "workspace"
MAX_HISTORY_CONTENTS = 24

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


class McpBridgeProtocol(Protocol):
    async def list_tools(self) -> list[McpToolSpec]: ...
    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ToolTrace:
    """Compact summary of an executed MCP tool call."""

    name: str
    args_preview: str
    ok: bool


@dataclass(frozen=True)
class AgentTurnResult:
    """Structured outcome of one user turn (text or Push-to-Talk audio)."""

    reply_text: str
    tool_calls: list[ToolTrace] = field(default_factory=list)
    metrics: dict[str, Any] | None = None
    model_updated: bool = False
    stl_path: str | None = None


def load_local_dotenv(env_path: Path | None = None) -> None:
    """Load non-empty KEY=VALUE entries from local `.env` into os.environ without logging values."""
    target = env_path or (_REPO_ROOT / ".env")
    if not target.is_file():
        return
    try:
        raw_lines = target.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return
    for raw in raw_lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if value and value[0] in ('"', "'") and value[-1] == value[0] and len(value) >= 2:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        if key and value and not os.environ.get(key):
            os.environ[key] = value


def normalize_audio_mime(mime: str | None) -> str:
    """Strip `;codecs=...` parameters so LLM/STT receives a clean audio MIME type."""
    base = str(mime or "audio/webm").split(";", 1)[0].strip().lower()
    return base or "audio/webm"


def load_system_prompt(prompt_path: Path | None = None) -> str:
    """Read Contour B CAD-Jarvis system prompt from `prompts/cad_system.md`."""
    return (prompt_path or DEFAULT_PROMPT_PATH).read_text(encoding="utf-8")


def _clean_json_schema(node: Any) -> Any:
    """Strip JSON Schema metadata keys unnecessary for tool declarations."""
    if isinstance(node, list):
        return [_clean_json_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    return {k: _clean_json_schema(v) for k, v in node.items() if k not in ("$schema", "title")}


def mcp_tools_to_genai_tools(mcp_tools: Sequence[McpToolSpec]) -> list[types.Tool]:
    """Convert MCP `tools/list` specs into `google-genai` `Tool` declarations."""
    declarations = [
        types.FunctionDeclaration(
            name=spec.name,
            description=spec.description,
            parameters_json_schema=_clean_json_schema(spec.input_schema or {"type": "object", "properties": {}}),
        )
        for spec in mcp_tools
    ]
    return [types.Tool(function_declarations=declarations)] if declarations else []


def _extract_metrics(result: dict[str, Any]) -> dict[str, Any] | None:
    audit = result.get("audit") if isinstance(result.get("audit"), dict) else result
    if not isinstance(audit, dict):
        return None
    keys = ("is_watertight", "volume_cm3", "shell_count", "boundary_edges", "non_manifold_edges", "triangle_count", "bounding_box")
    extracted = {k: audit[k] for k in keys if k in audit and audit[k] is not None}
    if "bounding_box" not in extracted and isinstance(result.get("bounding_box"), dict):
        extracted["bounding_box"] = result["bounding_box"]
    return extracted or None


def _args_preview(args: dict[str, Any]) -> str:
    if not args:
        return ""
    raw = json.dumps(args, ensure_ascii=False)
    return raw if len(raw) <= 72 else raw[:69] + "..."


def _read_confined_png(grid_png_str: str, workspace_dir: Path) -> bytes | None:
    """Read rendered Vision Loop PNG only if strictly inside `workspace_dir`."""
    try:
        candidate = Path(grid_png_str).resolve()
        candidate.relative_to(workspace_dir.resolve())
    except (OSError, ValueError):
        return None
    if not candidate.is_file() or candidate.suffix.lower() != ".png":
        return None
    return candidate.read_bytes()


class CadAgentLoop:
    """Runs bounded Gemini tool-calling + Vision Loop turns with retry & model cascade."""

    provider = "gemini"

    def __init__(
        self,
        mcp_bridge: McpBridgeProtocol,
        *,
        genai_client: Any | None = None,
        model: str | None = None,
        models: Sequence[str] | None = None,
        system_prompt: str | None = None,
        workspace_dir: Path | None = None,
        max_steps: int | None = None,
        sleep_fn: SleepFn = asyncio.sleep,
    ) -> None:
        self.mcp = mcp_bridge
        self._client = genai_client
        self.models = parse_gemini_models(explicit_model=model, explicit_models=models)
        self.model = self.models[0]
        self.system_prompt = system_prompt if system_prompt is not None else load_system_prompt()
        self.workspace_dir = (workspace_dir or DEFAULT_WORKSPACE_DIR).resolve()
        self.max_steps = parse_max_steps(max_steps)
        self._sleep_fn = sleep_fn
        self.history: list[types.Content] = []
        self._genai_tools: list[types.Tool] | None = None
        self.latest_metrics: dict[str, Any] | None = None

    def _get_client(self) -> Any:
        if self._client is None:
            api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
            if not api_key:
                raise RuntimeError("GEMINI_API_KEY is not set in environment or local .env.")
            self._client = genai.Client(api_key=api_key)
        return self._client

    async def _ensure_tools(self) -> list[types.Tool]:
        if self._genai_tools is None:
            self._genai_tools = mcp_tools_to_genai_tools(await self.mcp.list_tools())
        return self._genai_tools

    async def _emit(self, callback: EventCallback | None, event: dict[str, Any]) -> None:
        if callback is not None:
            await callback(event)

    def _promote_model(self, active_model: str) -> None:
        self.model = active_model
        if active_model in self.models and self.models[0] != active_model:
            self.models = [active_model, *[m for m in self.models if m != active_model]]

    async def run_turn(
        self,
        *,
        text: str | None = None,
        audio_bytes: bytes | None = None,
        audio_mime: str = "audio/webm",
        on_event: EventCallback | None = None,
    ) -> AgentTurnResult:
        """Execute a multimodal CAD turn with retry/fallback and Vision Loop."""
        user_parts: list[types.Part] = []
        if audio_bytes:
            user_parts.append(types.Part.from_bytes(data=audio_bytes, mime_type=normalize_audio_mime(audio_mime)))
            prompt_text = text.strip() if text and text.strip() else "Выполни голосовую инженерную команду по правилам CAD-Jarvis."
            user_parts.append(types.Part.from_text(text=prompt_text))
        elif text and text.strip():
            user_parts.append(types.Part.from_text(text=text.strip()))
        else:
            raise ValueError("Either non-empty text or audio_bytes is required.")

        self.history.append(types.Content(role="user", parts=user_parts))
        tools = await self._ensure_tools()
        client = self._get_client()

        traces: list[ToolTrace] = []
        model_updated = False
        latest_stl: str | None = None
        final_text = ""

        for step in range(self.max_steps):
            await self._emit(on_event, {"type": "thinking", "detail": f"step {step + 1}/{self.max_steps} ({self.model})"})
            config = types.GenerateContentConfig(system_instruction=self.system_prompt, tools=tools, temperature=0.2)
            snapshot_history = list(self.history)

            async def _invoke(model_name: str) -> Any:
                return await asyncio.to_thread(
                    client.models.generate_content,
                    model=model_name,
                    contents=snapshot_history,
                    config=config,
                )

            response, used_model = await call_with_model_cascade(
                self.models, _invoke, on_event=on_event, sleep_fn=self._sleep_fn
            )
            self._promote_model(used_model)

            candidates = getattr(response, "candidates", None) or []
            if candidates and getattr(candidates[0], "content", None) is not None:
                self.history.append(candidates[0].content)

            fn_calls = list(getattr(response, "function_calls", None) or [])
            if not fn_calls:
                final_text = (getattr(response, "text", None) or "").strip()
                break

            response_parts: list[types.Part] = []
            for fc in fn_calls:
                name = str(fc.name)
                args = dict(fc.args) if getattr(fc, "args", None) else {}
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
                response_parts.append(types.Part.from_function_response(name=name, response=clean_resp))
                if name == "render_multiview" and ok and isinstance(result.get("grid_png"), str):
                    png_bytes = _read_confined_png(result["grid_png"], self.workspace_dir)
                    if png_bytes:
                        response_parts.append(types.Part.from_bytes(data=png_bytes, mime_type="image/png"))

            self.history.append(types.Content(role="user", parts=response_parts))
        else:
            final_text = f"Достигнут лимит шагов агента ({self.max_steps}). Уточните задачу или проверьте состояние модели."

        if len(self.history) > MAX_HISTORY_CONTENTS:
            self.history = self.history[-MAX_HISTORY_CONTENTS:]
        return AgentTurnResult(final_text or "Готово.", traces, self.latest_metrics, model_updated, latest_stl)
