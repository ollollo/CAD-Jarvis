#!/usr/bin/env python3
"""Autonomous CAD-Jarvis local HTTP + WebSocket runtime server (127.0.0.1 only)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import sys
import threading
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import websockets.asyncio.server as ws_server

from cad_jarvis.runtime.agent_loop import CadAgentLoop, load_local_dotenv, normalize_audio_mime
from cad_jarvis.runtime.mcp_bridge import McpStdioBridge
from cad_jarvis.runtime.openai_compat import OpenAICompatAgentLoop

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_VIEWER_HTML = _REPO_ROOT / "viewer" / "index.html"
_DEFAULT_WORKSPACE = _REPO_ROOT / "workspace"
_ALLOWED_AUDIO_MIMES = frozenset({"audio/webm", "audio/wav", "audio/x-wav", "audio/ogg", "audio/mp4", "audio/mpeg"})
_MAX_AUDIO_BYTES = 6 * 1024 * 1024  # 6 MB decoded audio cap

logger = logging.getLogger("cad_jarvis.runtime.server")


class _ReuseThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _log_console(msg: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    print(f"[CAD-Jarvis] {msg}", file=stream, flush=True)


def resolve_latest_stl(workspace_dir: Path) -> Path | None:
    """Locate the active binary STL strictly inside `workspace/build/`."""
    build_dir = (workspace_dir / "build").resolve()
    if not build_dir.is_dir():
        return None
    for name in ("model.stl", "assembly.stl", "bench_enclosure.stl"):
        candidate = (build_dir / name).resolve()
        try:
            candidate.relative_to(build_dir)
        except ValueError:
            continue
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    stls = sorted(
        (p for p in build_dir.glob("*.stl") if p.is_file() and not p.is_symlink()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return stls[0] if stls else None


def _make_http_handler(
    *, viewer_html: Path, workspace_dir: Path, ws_port: int, metrics_getter: Callable[[], dict[str, Any] | None],
) -> type[BaseHTTPRequestHandler]:
    class CadViewerHttpHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("HTTP %s", format % args)

        def _send_bytes(self, status: HTTPStatus, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path in ("/", "/index.html"):
                if viewer_html.is_file():
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", viewer_html.read_bytes())
                else:
                    self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"viewer/index.html not found")
            elif path == "/config.json":
                payload = json.dumps({"ws_port": ws_port, "metrics": metrics_getter()}).encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", payload)
            elif path in ("/model.stl", "/workspace/build/model.stl"):
                stl_path = resolve_latest_stl(workspace_dir)
                if stl_path is None:
                    self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"No compiled STL found")
                else:
                    self._send_bytes(HTTPStatus.OK, "application/octet-stream", stl_path.read_bytes())
            else:
                self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"Not Found")

    return CadViewerHttpHandler


def build_agent_loop(
    bridge: McpStdioBridge,
    *,
    workspace_dir: Path,
    genai_client: Any | None = None,
) -> CadAgentLoop | OpenAICompatAgentLoop:
    """Select active LLM provider (`gemini` or `openai_compat`) from `LLM_PROVIDER`."""
    provider = (os.environ.get("LLM_PROVIDER") or "gemini").strip().lower()
    if provider == "openai_compat" and genai_client is None:
        return OpenAICompatAgentLoop(bridge, workspace_dir=workspace_dir)
    return CadAgentLoop(bridge, genai_client=genai_client, workspace_dir=workspace_dir)


async def handle_ws_message(
    raw_message: str,
    agent_loop: Any,
    send_json: Callable[[dict[str, Any]], Awaitable[None]],
    *,
    turn_lock: asyncio.Lock | None = None,
) -> None:
    """Validate and process one JSON WebSocket message (`text` or `audio`)."""
    try:
        payload = json.loads(raw_message)
    except json.JSONDecodeError:
        await send_json({"type": "error", "message": "Invalid JSON message."})
        return

    if not isinstance(payload, dict):
        await send_json({"type": "error", "message": "Message payload must be a JSON object."})
        return

    msg_type = payload.get("type")
    text_arg: str | None = None
    audio_bytes: bytes | None = None
    audio_mime = "audio/webm"

    if msg_type == "text":
        raw_text = payload.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            await send_json({"type": "error", "message": "Field 'text' must be a non-empty string."})
            return
        text_arg = raw_text.strip()
    elif msg_type == "audio":
        raw_mime = normalize_audio_mime(payload.get("mime"))
        if raw_mime not in _ALLOWED_AUDIO_MIMES:
            await send_json({"type": "error", "message": f"Unsupported audio mime type: {raw_mime}"})
            return
        data_b64 = payload.get("data_b64")
        if not isinstance(data_b64, str) or not data_b64.strip():
            await send_json({"type": "error", "message": "Field 'data_b64' must be non-empty base64."})
            return
        try:
            decoded = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, ValueError):
            await send_json({"type": "error", "message": "Invalid base64 audio payload."})
            return
        if len(decoded) == 0 or len(decoded) > _MAX_AUDIO_BYTES:
            await send_json({"type": "error", "message": "Audio payload empty or exceeds 6 MB limit."})
            return
        audio_bytes = decoded
        audio_mime = raw_mime
    else:
        await send_json({"type": "error", "message": f"Unsupported message type: {msg_type!r}"})
        return

    lock = turn_lock or asyncio.Lock()
    async with lock:
        try:
            result = await agent_loop.run_turn(text=text_arg, audio_bytes=audio_bytes, audio_mime=audio_mime, on_event=send_json)
            await send_json(
                {
                    "type": "reply",
                    "text": result.reply_text,
                    "tool_calls": [{"name": tc.name, "args_preview": tc.args_preview, "ok": tc.ok} for tc in result.tool_calls],
                    "metrics": result.metrics,
                    "model_updated": result.model_updated,
                }
            )
        except Exception as exc:
            logger.exception("Agent turn failed")
            await send_json({"type": "error", "message": str(exc)})


async def run_runtime_server(
    *,
    http_port: int = 8765,
    ws_port: int | None = None,
    workspace_dir: Path | None = None,
    viewer_html: Path | None = None,
    stop_event: asyncio.Event | None = None,
    on_ready: Callable[[int, int], None] | None = None,
    genai_client: Any | None = None,
) -> None:
    """Start stdio MCP bridge, WebSocket server (main asyncio loop), and daemon HTTP viewer."""
    ws_port_eff = ws_port if ws_port is not None else (0 if http_port == 0 else http_port + 1)
    ws_dir = (workspace_dir or _DEFAULT_WORKSPACE).resolve()
    html_path = viewer_html or _DEFAULT_VIEWER_HTML
    turn_lock = asyncio.Lock()
    clients: set[Any] = set()

    _log_console("Connecting to local MCP stdio server (cad_jarvis.mcp_server.server)...")
    async with McpStdioBridge(workspace_dir=ws_dir) as bridge:
        tools = await bridge.list_tools()
        _log_console(f"MCP connected: {len(tools)} tools ready.")
        agent_loop = build_agent_loop(bridge, workspace_dir=ws_dir, genai_client=genai_client)

        async def _ws_handler(websocket: Any) -> None:
            clients.add(websocket)
            peer = getattr(websocket, "remote_address", "client")
            _log_console(f"WS connected: {peer} (active={len(clients)})")

            async def _send(event: dict[str, Any]) -> None:
                raw = json.dumps(event, ensure_ascii=False)
                if event.get("type") == "model_updated":
                    await asyncio.gather(*(c.send(raw) for c in list(clients)), return_exceptions=True)
                else:
                    await websocket.send(raw)

            try:
                async for message in websocket:
                    if isinstance(message, bytes):
                        await _send({"type": "error", "message": "Binary WebSocket frames are not supported; send JSON."})
                        continue
                    await handle_ws_message(message, agent_loop, _send, turn_lock=turn_lock)
            except Exception as exc:
                _log_console(f"WS handler error ({peer}): {exc}", err=True)
            finally:
                clients.discard(websocket)
                _log_console(f"WS disconnected: {peer} (active={len(clients)})")

        # Bind WebSocket server FIRST so port is guaranteed open before HTTP viewer serves HTML.
        async with ws_server.serve(_ws_handler, "127.0.0.1", ws_port_eff, max_size=10 * 1024 * 1024) as ws_srv:
            actual_ws_port = int(ws_srv.sockets[0].getsockname()[1])
            handler_cls = _make_http_handler(
                viewer_html=html_path, workspace_dir=ws_dir, ws_port=actual_ws_port,
                metrics_getter=lambda: agent_loop.latest_metrics,
            )
            httpd = _ReuseThreadingHTTPServer(("127.0.0.1", http_port), handler_cls)
            actual_http_port = int(httpd.server_address[1])
            http_thread = threading.Thread(target=httpd.serve_forever, name="cad-jarvis-http", daemon=True)
            http_thread.start()

            if agent_loop.provider == "openai_compat":
                key_status = "set" if (os.environ.get("OPENAI_COMPAT_API_KEY") or "").strip() else "missing"
                stt_status = "groq-whisper" if (os.environ.get("GROQ_API_KEY") or "").strip() else "text-only"
                key_info = f"OPENAI_COMPAT_API_KEY: {key_status} | Voice STT: {stt_status}"
            else:
                key_status = "set" if (os.environ.get("GEMINI_API_KEY") or "").strip() else "missing"
                key_info = f"GEMINI_API_KEY: {key_status}"
            models_str = " -> ".join(getattr(agent_loop, "models", [agent_loop.model]))
            _log_console(f"WebSocket listening on ws://127.0.0.1:{actual_ws_port}")
            _log_console(f"HTTP viewer listening on http://127.0.0.1:{actual_http_port}")
            _log_console(
                f"Provider: {agent_loop.provider} | Models: {models_str} | "
                f"Max steps: {agent_loop.max_steps} | {key_info} | Press Ctrl+C to stop."
            )
            if on_ready is not None:
                on_ready(actual_http_port, actual_ws_port)
            try:
                if stop_event is not None:
                    await stop_event.wait()
                else:
                    await asyncio.Future()
            finally:
                httpd.shutdown()
                httpd.server_close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", stream=sys.stderr)
    _log_console("Starting CAD-Jarvis autonomous runtime...")
    load_local_dotenv()
    raw_port = (os.environ.get("CAD_JARVIS_PORT") or "8765").strip()
    try:
        http_port = int(raw_port)
    except ValueError:
        http_port = 8765
    try:
        asyncio.run(run_runtime_server(http_port=http_port))
        return 0
    except KeyboardInterrupt:
        _log_console("Stopped by user.")
        return 0
    except Exception as exc:
        _log_console(f"Fatal runtime error: {exc}", err=True)
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
