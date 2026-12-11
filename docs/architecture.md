# CAD-Jarvis — Architecture

- **Harness:** `antigravity`
- **Model Family:** `gemini`
- **Template Engine:** `project-seed`
- **Target Platform:** Windows 11 (Intel Core i5-10210U, 7.83 GB available RAM)

## 1. System Overview & Goals

**CAD-Jarvis** is an engineering parametric CAD assistant with voice control (Push-to-Talk) and visual feedback (Vision Loop) targeting FDM/SLA 3D printing on resource-constrained Windows 11 hardware.

### Core Non-Functional Constraints
- **Windows-First execution:** Headless CLI invocations strictly through `openscad.com --backend=manifold` (never `openscad.exe` GUI), UTF-8 I/O, no `shell=True`, mandatory subprocess timeouts.
- **Runtime RAM budget:** Target host has **7.83 GB** available RAM. In production runtime mode (with Contour A / Antigravity closed), the entire active stack (runtime LLM client/orchestrator + headless OpenSCAD/Manifold + thin Three.js STL viewer) MUST stay strictly **< 1 GB RAM**.
- **Deterministic geometry:** Parametric OpenSCAD + `BOSL2` library; `minkowski()` is forbidden due to CPU/RAM spikes on i5-10210U.
- **Zero-dependency control plane:** Bootstrap, verification, tests, and Code-Mode CLI tools remain 100% Python stdlib.

## 2. Four-Contour System Architecture

| Contour | Role | Key Stack & Artifacts | Status |
| :--- | :--- | :--- | :--- |
| **Contour A (Dev & Governance)** | Repository engineering, verification, ADR memory, adapter sync. **Closed during production CAD sessions** to preserve RAM. | Google Antigravity + `project-seed` (`AGENTS.md`, `.seed/`, `.agents/skills/`, `.agents/tools/`) | Active (Stage 1) |
| **Contour B (Runtime Reasoning & Voice)** | Interactive CAD dialog, Push-to-Talk voice input, Vision Loop inspection of rendered views. | `google-genai` orchestrator (`src/cad_jarvis/runtime/agent_loop.py`) + `prompts/cad_system.md` + browser `MediaRecorder` PTT & `speechSynthesis` TTS | Active (Stage 5: standalone Gemini + MCP + Vision Loop runtime verified) |
| **Contour C (Geometry & Tooling Engine)** | Parametric `.scad` compilation, mesh validation, multi-angle preview rendering. Evolves from Code-Mode CLI to local MCP server. | OpenSCAD Development Snapshot (`openscad.com --backend=manifold`) + `BOSL2`; Stage 2 Code-Mode stdlib CLI (`.agents/tools/scad_probe.py`); Stage 3 lightweight Python core (`src/cad_jarvis/`); Stage 4 local stdio MCP server (`src/cad_jarvis/mcp_server/server.py`, registered as `cad_jarvis_mcp`) | Active (Stage 4: `cad_jarvis_mcp` stdio server audited, registered & verified) |
| **Contour D (Visualization)** | Lightweight live 3D model inspection and camera telemetry without heavy desktop CAD GUIs. | Thin browser-based STL viewer (`viewer/index.html`, `Three.js` on-demand render + `STLLoader` + Y-axis clipping + `127.0.0.1` HTTP/WebSocket bridge) | Active (Stage 5: standalone Three.js HUD & WebSocket live reload verified) |

### Current Repository Components

| Component | Responsibility | Location |
| :--- | :--- | :--- |
| Seed Engine & Policies | Hydration, adapter sync, AST/security verification, HITL policy | `.seed/` |
| Agent Skills & Code-Mode CLI | On-demand skills (`project-memory`, `capability-forge`) and `--describe` stdlib CLI tools (`repo_inspect.py`, `scad_probe.py`) | `.agents/` |
| Architecture & ADR Memory | System design documentation and numbered decision records | `docs/` |
| Stdlib Verification Tests | Cross-platform stdlib `unittest` suites for seed invariants and `scad_probe.py` | `tests/` |
| Application Runtime Core & MCP Server | Headless OpenSCAD runner, pure-stdlib binary STL auditor, `import("model.stl")` 4-view `Pillow` Vision Loop (`1024×1024`), confined workspace snapshot store, 8-tool stdio MCP server (`cad_jarvis_mcp`), and standalone Gemini/WebSocket runtime (`runtime/`) | `src/cad_jarvis/`, `src/cad_jarvis/mcp_server/`, `src/cad_jarvis/runtime/` (Stages 3–5 active) |
| Live 3D Viewer & Voice HUD | Zero-build `Three.js` + `STLLoader` + Y-cutaway + browser Push-to-Talk (`MediaRecorder`) & TTS (`speechSynthesis`) | `viewer/index.html` (Stage 5 active) |
| Application Test Suite | `unittest` unit, mock, and live integration tests for `src/cad_jarvis/`, `cad_jarvis_mcp`, and `runtime/` (executed inside `.venv`) | `tests_app/` (Stages 3–5 active) |
| Runtime Prompts | Contour B CAD system prompt separated from Contour A `AGENTS.md` | `prompts/cad_system.md` (Stage 4 active) |
| 3D Modeling Workspace *(local)* | Reference parametric examples (`workspace/examples/bench_enclosure.scad`), gitignored rollback snapshots (`workspace/.snapshots/`), and gitignored `workspace/build/` artifacts | `workspace/` *(examples tracked; builds & snapshots gitignored)* |

## 3. Dependency Boundary & Data Flow

### Stdlib vs. Application Dependency Boundary
- **Strict stdlib-only zone** (enforced via AST inspection in `.seed/scripts/verify.py` -> `_check_zero_external_deps`):
  - `.seed/`
  - `.agents/tools/`
  - `tests/`
- **Application runtime zone** (outside `verify.py` AST scan, isolated in `.venv/`):
  - `src/cad_jarvis/` and `tests_app/` — binary-wheel-only dependencies (`Pillow`, `mcp`, `google-genai`, `websockets`). `trimesh`, `numpy`, `scipy`, `pyaudio`, `sounddevice`, and `fastapi` remain excluded.

### Target Runtime Data Flow (Contours B -> C -> D)
1. User issues a parametric design request (text or Push-to-Talk voice) to Contour B (`prompts/cad_system.md`).
2. Contour B emits/updates parametric OpenSCAD (`BOSL2`) code in `workspace/` (guarded by `workspace_store.py` with path confinement and 20-snapshot ring-buffer rollback) and invokes Contour C.
3. Contour C runs `openscad.com --backend=manifold` once to compile a binary STL in `workspace/build/`, validates mesh integrity via `audit_binary_stl()` (watertightness, edges, volume, connected shells, bounding box), renders 4 orthographic views (`512×512`) in parallel via a minimal `import("<posix_stl_path>")` proxy (`assembly` or Y-center `cutaway`), and stitches a `1024×1024` Vision Loop grid via `Pillow`.
4. Contour D (Three.js + WebSocket) reloads the rendered STL in the browser; rendered preview grids feed back into Contour B's Vision Loop for geometry verification.

### Windows 11 Host Notes (Verified in Stages 2 & 3)
- `openscad.com` (OpenSCAD Nightly `2026.12.08`, Manifold `3.5.5`) is installed at `C:\Program Files\OpenSCAD (Nightly)\openscad.com` and resolved via `PATH` (`OPENSCAD_BIN` -> `PATH` -> default Windows Nightly path; `openscad.exe` is rejected).
- `BOSL2` remains at `%USERPROFILE%\OneDrive\Документы\OpenSCAD\libraries\BOSL2` and resolves **natively** without setting `OPENSCADPATH` in OpenSCAD `2026.12.08`, with automatic fallback discovery and Windows 8.3 short-path (`GetShortPathNameW`) support.
- OpenSCAD `2026.12.08` requires repeated `--summary=geometry --summary=bounding-box` flags, emits `WARNING:`/`ERROR:` on `stdout` under Windows `openscad.com`, and requires POSIX slashes (`Path.as_posix()`) inside generated `import("...")` `.scad` proxies.
- **Verified i5-10210U Stage 3 Benchmark (`workspace/examples/bench_enclosure.scad`, 80×50×24 mm, 2,206 triangles, `29.8731 cm³`, `shell_count=1`, `is_watertight=True`):**
  - `assembly` (`import(stl)`, `max_workers=2`): compile `1007.75 ms`, 4-view render `722.23 ms`, stitch `94.95 ms`, total `2005.09 ms` (**3.67× faster** than `2647.04 ms` for 4 direct `.scad` renders).
  - `cutaway` (`import(stl)` + Y-plane `difference()`, `max_workers=2`): compile `941.51 ms`, 4-view render `698.83 ms`, stitch `45.49 ms`, total `1888.77 ms` (**3.79× faster**).
  - Peak Python process RAM: `35.21 MB` working set (`GetProcessMemoryInfo`), `1.58 MB` Python heap (`tracemalloc`).

## 4. Version Control Strategy

- **Code repository (`https://github.com/ollollo/CAD-Jarvis.git`):**
  - Tracks engineering code, policies, docs, ADRs, prompts, and tests only.
  - Branch model: protected `main` + short-lived feature branches (`feat/<topic>`, `fix/<topic>`, `chore/<topic>`).
  - Commit format: Conventional Commits (`feat(...)`, `fix(...)`, `chore(...)`, `docs(...)`).
  - Heavy 3D binaries (`*.stl`, `*.3mf`), build outputs (`workspace/build/`), virtualenvs (`.venv/`), secrets (`.env`), and generated harness adapters (`.agents/rules/`, `.agents/mcp.json`) are excluded via `.gitignore`.
- **3D scene rollback snapshots (`workspace/`):**
  - Modeling iterations and rollback checkpoints are managed locally inside `workspace/` so frequent CAD design tweaks never pollute the software Git history.

## 5. Security & Operational Constraints

- Secrets are supplied strictly via environment variables (documented in `.env.example`); `.env` is gitignored and never read or logged by agents.
- Sandbox, approval, and capability policies live in `.seed/capabilities.json` and `.seed/policies/security.json`.
- **Code Mode First & Audited MCP:** `default_active_servers = 1` (Stage 4 HITL-approved `cad_jarvis_mcp` stdio server, audited against `.agents/skills/capability-forge/audit-checklist.md`, `env_refs` only). Any additional MCP server requires a fresh `capability-forge` audit and explicit HITL approval (`mcp_install`).
- **HITL Gates:** `destructive_shell`, `production_deploy`, `secret_access`, `mcp_install`, `external_network_mutation` (including `git push`).

## 6. Decision Log (ADR Index)

- [000-template.md](decisions/000-template.md) — ADR template
- [001-initial-stack.md](decisions/001-initial-stack.md) — Initial CAD engine, tooling progression, prompt separation, and version control boundaries
- [002-scad-probe-cli-and-bosl2-benchmark.md](decisions/002-scad-probe-cli-and-bosl2-benchmark.md) — Stage 2 `scad_probe.py` Code-Mode CLI contract, OpenSCAD Nightly quirks, native OneDrive `BOSL2` resolution, and i5-10210U benchmark
- [003-cad-core-lightweight-audit.md](decisions/003-cad-core-lightweight-audit.md) — Stage 3 lightweight `src/cad_jarvis/` core, pure-stdlib binary STL auditor (dropping `trimesh`/`numpy`), `import("model.stl")` 4-view Vision Loop speedup, and `tests/` vs `tests_app/` boundary
- [004-mcp-server-and-runtime-prompt.md](decisions/004-mcp-server-and-runtime-prompt.md) — Stage 4 local stdio MCP server (`cad_jarvis_mcp`, 8 typed tools), `capability-forge` audit & SeeD registration, and Contour B runtime prompt (`prompts/cad_system.md`)
- [005-live-viewer-and-voice-runtime.md](decisions/005-live-viewer-and-voice-runtime.md) — Stage 5 standalone localhost `Three.js` 3D viewer, browser Push-to-Talk/TTS HUD, and `google-genai` + MCP Vision Loop runtime
- [006-api-resilience-and-provider-fallback.md](decisions/006-api-resilience-and-provider-fallback.md) — Stage 6 API resilience (`429` backoff retry, `GEMINI_MODELS` cascade, compressed `AUDIT+VISION` loop, and zero-dep `openai_compat` + Groq Whisper STT fallback)
