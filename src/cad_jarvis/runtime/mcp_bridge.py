"""Async stdio MCP client bridge to `cad_jarvis.mcp_server.server`."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class McpToolSpec:
    """Normalized MCP tool specification from `tools/list`."""

    name: str
    description: str
    input_schema: dict[str, Any]


def _extract_tool_payload(result: Any) -> dict[str, Any]:
    """Extract structured dict payload from an MCP `CallToolResult`."""
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return dict(structured)

    content = getattr(result, "content", None) or []
    texts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())
    joined = "\n".join(texts)
    if joined:
        try:
            parsed = json.loads(joined)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    is_err = bool(getattr(result, "is_error", False) or getattr(result, "isError", False))
    if is_err:
        return {"ok": False, "error": joined or "MCP tool execution error."}
    return {"ok": True, "text": joined}


class McpStdioBridge:
    """Manages a persistent stdio subprocess session with `cad_jarvis_mcp`."""

    def __init__(
        self,
        *,
        python_exe: str | Path | None = None,
        workspace_dir: str | Path | None = None,
        default_timeout: float = 60.0,
    ) -> None:
        self.python_exe = str(python_exe or sys.executable)
        self.workspace_dir = Path(workspace_dir) if workspace_dir is not None else (_REPO_ROOT / "workspace")
        self.default_timeout = float(default_timeout)
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._tools_cache: list[McpToolSpec] = []

    async def start(self) -> list[McpToolSpec]:
        """Spawn the local stdio MCP server, run `initialize`, and cache `tools/list`."""
        if self._session is not None:
            return list(self._tools_cache)

        env = dict(os.environ)
        env["CAD_JARVIS_WORKSPACE"] = str(self.workspace_dir)
        params = StdioServerParameters(
            command=self.python_exe,
            args=["-m", "cad_jarvis.mcp_server.server"],
            env=env,
            cwd=_REPO_ROOT,
        )
        stack = AsyncExitStack()
        try:
            read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await asyncio.wait_for(session.initialize(), timeout=20.0)
            self._stack = stack
            self._session = session
            self._tools_cache = await self.list_tools()
            return list(self._tools_cache)
        except Exception:
            await stack.aclose()
            raise

    async def list_tools(self) -> list[McpToolSpec]:
        """Fetch tool specifications from the connected MCP server."""
        if self._session is None:
            raise RuntimeError("McpStdioBridge is not started.")
        response = await asyncio.wait_for(self._session.list_tools(), timeout=15.0)
        specs: list[McpToolSpec] = []
        for tool in getattr(response, "tools", []) or []:
            raw_schema = getattr(tool, "input_schema", None)
            if raw_schema is None:
                raw_schema = getattr(tool, "inputSchema", None)
            schema = dict(raw_schema) if isinstance(raw_schema, dict) else {"type": "object", "properties": {}}
            specs.append(
                McpToolSpec(
                    name=str(tool.name),
                    description=str(getattr(tool, "description", "") or ""),
                    input_schema=schema,
                )
            )
        self._tools_cache = specs
        return list(specs)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Proxy a `tools/call` invocation to `cad_jarvis_mcp` with explicit timeout."""
        if self._session is None:
            raise RuntimeError("McpStdioBridge is not started.")
        eff_timeout = self.default_timeout if timeout is None else float(timeout)
        try:
            result = await asyncio.wait_for(
                self._session.call_tool(
                    name,
                    arguments or {},
                    read_timeout_seconds=eff_timeout,
                ),
                timeout=eff_timeout + 5.0,
            )
            return _extract_tool_payload(result)
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"MCP tool '{name}' timed out after {eff_timeout:.1f}s."}
        except Exception as exc:
            return {"ok": False, "error": f"MCP tool '{name}' failed: {exc}"}

    async def close(self) -> None:
        """Terminate the stdio MCP subprocess cleanly."""
        self._session = None
        if self._stack is not None:
            stack = self._stack
            self._stack = None
            await stack.aclose()

    async def __aenter__(self) -> McpStdioBridge:
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()
