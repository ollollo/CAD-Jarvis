# ADR-005: Standalone Live 3D Viewer (Three.js), Push-to-Talk Voice UI, and Gemini MCP Runtime

- **Status:** Accepted
- **Date:** 2026-12-11
- **Deciders:** CAD-Jarvis Lead Systems Engineer & Project Owner

## Context

With the CAD core (Stage 3, [ADR-003](003-cad-core-lightweight-audit.md)) and 8-tool local stdio MCP server + runtime prompt (Stage 4, [ADR-004](004-mcp-server-and-runtime-prompt.md)) verified, Stage 5 completes Contours B and D so the user can **close Google Antigravity completely** and operate `CAD-Jarvis` in a standalone low-RAM mode (`< 1 GB` total RAM on Windows 11, Intel Core i5-10210U / Intel UHD, 7.83 GB RAM).

Core constraints:
1. **Zero Python audio C-dependencies:** Avoid `pyaudio`, `sounddevice`, `portaudio`, `fastapi`, `uvicorn`, or Node/npm build chains.
2. **Localhost-only security:** Bind strictly to `127.0.0.1`, read `GEMINI_API_KEY` from process environment / local `.env` at runtime without ever logging secrets, and confine all PNG/STL file reads strictly inside `workspace/`.
3. **Real Vision Loop:** When Gemini calls `render_multiview`, the runtime must attach the generated `1024×1024` 4-view PNG bytes (`Part.from_bytes`) back into the tool-response turn so the model inspects actual geometry visually.

## Decision

1. **Minimal Binary-Wheel Runtime Dependencies (`.venv` only):**
   - Installed `google-genai` (`3.9.0`) and `websockets` (`17.4`) strictly with `--only-binary=:all:` into `.venv`.
   - Zero audio libraries in Python and zero npm/Node toolchain on the frontend.

2. **Three Compact Runtime Modules (`src/cad_jarvis/runtime/`, each `<= 300` lines):**
   - `mcp_bridge.py`: Async `McpStdioBridge` using the official `mcp` SDK (`stdio_client` + `ClientSession`) spawning `.venv/Scripts/python.exe -m cad_jarvis.mcp_server.server`, caching `tools/list`, and proxying `tools/call` with explicit timeouts.
   - `agent_loop.py`: `CadAgentLoop` loading `prompts/cad_system.md` as `system_instruction`, converting all 8 MCP tool schemas into `google-genai` `FunctionDeclaration` (`parameters_json_schema`), accepting text or Push-to-Talk audio bytes (`audio/webm`, `audio/wav`, etc.), running up to 10 tool-calling steps, and executing the **Vision Loop** by reading confined `workspace/` PNGs from `render_multiview` and attaching `types.Part.from_bytes(..., mime_type="image/png")`.
   - `server.py` (`python -m cad_jarvis.runtime.server`): Runs a lightweight stdlib `ThreadingHTTPServer` on `127.0.0.1:8765` (serving `viewer/index.html`, `/config.json`, and latest `workspace/build/*.stl` with `Cache-Control: no-store`) alongside an async `websockets` server on `127.0.0.1:8766` streaming `thinking`, `tool_call`, `model_updated`, `reply`, and `error` events.

3. **Zero-Build Engineering 3D HUD (`viewer/index.html`):**
   - Single static HTML file loading `Three.js` (`0.170.0`), `OrbitControls`, and `STLLoader` via ES Module `importmap` CDN.
   - Native OpenSCAD `Z-up` coordinate frame, **on-demand rendering** (`renderOnce()` on orbit/resize/reload instead of a continuous 60fps loop to avoid heating Intel UHD), `Wireframe` and `Edges` toggles, Y-axis `Cutaway` slider (`localClippingEnabled`), live telemetry (`Watertight`, `Shell Count`, `Volume`, `Triangles`, `Bounding Box`), MCP tool feed, browser-only Push-to-Talk (`Space` + `MediaRecorder API`), text chat fallback, and `window.speechSynthesis` (`ru-RU`) TTS toggle.

## Alternatives Considered

1. **FastAPI + Uvicorn + PyAudio local voice daemon:** Rejected due to heavy dependency footprint, C-extension build risks (`portaudio` on Python 3.14 Windows), and redundant HTTP stack when stdlib `ThreadingHTTPServer` + `websockets` handles localhost static + WS cleanly.
2. **React + Vite + Three.js frontend build pipeline:** Rejected to avoid `node_modules` bloat and keep Contour D zero-build, inspectable, and instant to serve.
3. **Continuous `requestAnimationFrame` loop in Three.js:** Rejected to keep Intel UHD GPU and CPU idle (~0%) between interactions on the i5-10210U laptop.

## Consequences

- **Positive:**
  - Single-command standalone launch (`.venv\Scripts\python.exe -m cad_jarvis.runtime.server`) with Antigravity closed, accessible at `http://127.0.0.1:8765`.
  - Complete end-to-end multimodal loop (Voice/Text -> Gemini -> MCP stdio -> OpenSCAD Manifold + Pure-Stdlib Audit + 4-View Vision Loop -> Live Three.js STL reload + Browser TTS).
  - Stdlib governance boundary (`verify.py` 12/12 and `tests/`) remains untouched and green; all runtime tests are isolated in `tests_app/test_runtime_bridge.py` with mocked Gemini calls.
- **Negative / Trade-offs:**
  - Browser CDN importmap for `Three.js` requires internet access on first load (until browser cache warms); an offline local vendor copy of `three.module.js` can be added in a future enhancement if air-gapped operation is needed.
- **Follow-ups:**
  - End-to-end live session testing with user's `GEMINI_API_KEY` and microphone Push-to-Talk on Windows 11 with Antigravity closed.
