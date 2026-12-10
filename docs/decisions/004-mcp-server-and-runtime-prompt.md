# ADR-004: Local OpenSCAD MCP Server (`cad_jarvis_mcp`) and Runtime System Prompt (`prompts/cad_system.md`)

- **Status:** Accepted
- **Date:** 2026-12-11
- **Deciders:** CAD-Jarvis Lead Systems Engineer & Project Owner

## Context

After completing the lightweight CAD core (`src/cad_jarvis/`) in [ADR-003](003-cad-core-lightweight-audit.md), Stage 4 transitions Contour C into a host-routable local Model Context Protocol (MCP) server and establishes Contour B's dedicated CAD runtime system prompt (`prompts/cad_system.md`), separate from Contour A's repository governance (`AGENTS.md`).

Key requirements and constraints:
1. **Capability-Forge governance:** Follow `.agents/skills/capability-forge/SKILL.md` and pass `.agents/skills/capability-forge/audit-checklist.md` before registering the MCP server in `.seed/capabilities.json` and activating `default_active_servers = 1` (with explicit HITL approval).
2. **Core isolation & stdio hygiene:** Keep `scad_runner.py`, `mesh_audit.py`, `vision_grid.py`, and `workspace_store.py` unmodified; expose a thin `stdio`-only MCP orchestrator that logs strictly to `sys.stderr`, enforces `workspace/` confinement, and never reads or logs `.env`/secrets.
3. **Binary-only dependency discipline:** Install `mcp` SDK in `.venv` strictly via `--only-binary=:all:` without compiling native extensions from source, while preserving the 100% stdlib boundary across `.seed/`, `.agents/tools/`, and `tests/`.

## Decision

1. **Local Stdio MCP Server (`src/cad_jarvis/mcp_server/server.py`):**
   - Installed official `mcp 2.3.0` (`MCPServer` + Pydantic v2 JSON schemas) strictly via prebuilt wheels (`--only-binary=:all:`) into `.venv` (CPython `3.14.2`). Note: in `mcp 2.x`, `FastMCP` was renamed to `mcp.server.mcpserver.MCPServer`.
   - Exposes exactly **8 strictly typed tools** over JSON-RPC 2.0 `stdio`:
     1. `get_project_state()` — reads `params.scad`, `parts/*.scad`, `assembly.scad`, latest `summary.json`, snapshot count.
     2. `update_params(updates)` — atomic comment-preserving updates in `params.scad` with injection protection and pre-edit snapshot.
     3. `write_part_module(filename, code)` — writes `workspace/parts/<filename>` enforced by both Pydantic regex `^[a-z0-9_]+\.scad$` and `WorkspaceStore` path/symlink confinement.
     4. `write_assembly(code)` — writes `workspace/assembly.scad` strictly inside `workspace/` with non-empty validation and pre-edit snapshot.
     5. `render_multiview(mode="assembly"|"cutaway", defines=None, include_base64=False)` — single-compile + POSIX `import()` proxy 4-view `1024×1024` Vision Loop grid in `workspace/build/` returning dimensions, audit metrics, local path, and optional base64 PNG.
     6. `check_printability()` — compiles `workspace/assembly.scad` and runs `audit_binary_stl()` (`is_watertight`, `volume_cm3`, `shell_count`, `boundary_edges`, `non_manifold_edges`).
     7. `rollback_step(steps=1)` — restores `.scad` state from the 20-snapshot ring buffer without touching `build/`.
     8. `export_manufacturing(format="stl"|"3mf")` — exports slicer-ready geometry at `$fn = 64` into `workspace/build/`.
   - Invoked via `.venv/Scripts/python.exe -m cad_jarvis.mcp_server.server` with clean `sys.stderr` logging and zero `stdout` pollution.

2. **SeeD Registration & Adapter Sync:**
   - Completed all applicable items of `.agents/skills/capability-forge/audit-checklist.md`:
     - Scope justified (stateful multi-tool routing for Contour B runtime sessions), inputs/outputs/errors documented.
     - Zero hardcoded secrets; optional non-secret runtime variables (`OPENSCAD_BIN`, `OPENSCADPATH`, `CAD_JARVIS_WORKSPACE`) declared strictly via `env_refs` and documented in `.env.example`.
     - Zero `shell=True`, strict `workspace/` confinement, explicit HITL authorization (`mcp_install`).
   - Registered `cad_jarvis_mcp` in `.seed/capabilities.json`, updated `mcp_policy.default_active_servers` to `1` in `.seed/policies/security.json`, compiled `.agents/mcp.json` via `python .seed/scripts/hydrate.py --sync-adapters`, and generalized `tests/test_matrix.py` (stdlib-only) to validate adapter MCP output against `capabilities.json`.

3. **Contour B Runtime Prompt (`prompts/cad_system.md`):**
   - Authoritative Gemini runtime system prompt encoding millimeter-only FDM/SLA tolerances (walls `>= 2.0 mm`, clearances `0.25 mm`, hole compensation `+0.2 mm`, `eps = 0.02`, `BOSL2`, strict ban on `minkowski()`), the mandatory `INSPECT -> PLAN -> EDIT -> AUDIT -> VISION -> REPORT` loop, 2–3 sentence TTS-friendly voice reports, and a bounded (max 3 attempts) self-healing protocol for non-watertight or disconnected (`shell_count > 1`) meshes.

## Alternatives Considered

1. **Hand-rolled stdlib JSON-RPC loop without `mcp` SDK:** Considered from `templates/mcp-server.tmpl.py`, but rejected for Stage 4 because official `mcp 2.3.0` (`MCPServer` + Pydantic) provides validated JSON-RPC 2.0 framing, strict input/output JSON Schema generation, and forward compatibility with MCP clients (Antigravity, Claude Code, Codex).
2. **HTTP/SSE transport instead of `stdio`:** Rejected to avoid opening local network sockets, minimize attack surface, and preserve zero-port-conflict local execution on Windows 11.
3. **Keeping Contour B CAD instructions inside `AGENTS.md`:** Rejected per [ADR-001](001-initial-stack.md) so Contour A repository engineering rules stay small (`< 24 KB`) and decoupled from Contour B modeling instructions.

## Consequences

- **Positive:**
  - Any MCP-compatible runtime host (Antigravity or Stage 5 Contour B orchestrator) can now inspect, edit (`params.scad`, `parts/*.scad`, `assembly.scad`), validate, visually verify (`assembly` + `cutaway`), roll back, and export parametric 3D models through 8 deterministic, schema-validated tools.
  - All three verification gates (`verify.py` 12/12, stdlib `tests/`, and `.venv` `tests_app/` including live stdio JSON-RPC handshake) pass with exit code `0`.
- **Negative / Trade-offs:**
  - `mcp 2.3.0` introduces transitive Python dependencies inside `.venv` (`pydantic`, `anyio`, `starlette`, `httpx2`, `pywin32`, etc.); all installed strictly from prebuilt wheels and isolated from the stdlib governance boundary.
- **Follow-ups:**
  - Stage 5: build the thin Three.js + WebSocket live STL viewer (Contour D) and Push-to-Talk voice bridge wired to `prompts/cad_system.md` and `cad_jarvis_mcp`.
