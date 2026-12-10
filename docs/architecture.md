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
| **Contour B (Runtime Reasoning & Voice)** | Interactive CAD dialog, Push-to-Talk voice input, Vision Loop inspection of rendered views. | Runtime LLM + dedicated system prompt `prompts/cad_system.md` + PTT audio bridge | Planned |
| **Contour C (Geometry & Tooling Engine)** | Parametric `.scad` compilation, mesh validation, multi-angle preview rendering. Evolves from Code-Mode CLI to local MCP server. | OpenSCAD Development Snapshot (`openscad.com --backend=manifold`) + `BOSL2`; Stage 2 Code-Mode stdlib CLI (`.agents/tools/scad_probe.py`); later local Python MCP server (`src/cad_jarvis/` with `Pillow`/`trimesh`) | Active (Stage 2: `scad_probe.py` CLI & benchmark verified) |
| **Contour D (Visualization)** | Lightweight live 3D model inspection and camera telemetry without heavy desktop CAD GUIs. | Thin browser-based STL viewer (`Three.js` + `WebSocket`) | Planned |

### Current Repository Components

| Component | Responsibility | Location |
| :--- | :--- | :--- |
| Seed Engine & Policies | Hydration, adapter sync, AST/security verification, HITL policy | `.seed/` |
| Agent Skills & Code-Mode CLI | On-demand skills (`project-memory`, `capability-forge`) and `--describe` stdlib CLI tools (`repo_inspect.py`, `scad_probe.py`) | `.agents/` |
| Architecture & ADR Memory | System design documentation and numbered decision records | `docs/` |
| Stdlib Verification Tests | Cross-platform stdlib `unittest` suites for seed invariants and `scad_probe.py` | `tests/` |
| Application Runtime *(planned)* | Local Python MCP server, OpenSCAD runner, Vision Loop (`Pillow`/`trimesh`), Three.js viewer bridge | `src/cad_jarvis/` *(not yet created)* |
| Runtime Prompts *(planned)* | Contour B CAD system prompt separated from Contour A `AGENTS.md` | `prompts/cad_system.md` *(not yet created)* |
| 3D Modeling Workspace *(local)* | Reference parametric examples (`workspace/examples/bench_enclosure.scad`), rollback snapshots, and gitignored `workspace/build/` artifacts | `workspace/` *(examples tracked; builds gitignored)* |

## 3. Dependency Boundary & Data Flow

### Stdlib vs. Application Dependency Boundary
- **Strict stdlib-only zone** (enforced via AST inspection in `.seed/scripts/verify.py` -> `_check_zero_external_deps`):
  - `.seed/`
  - `.agents/tools/`
  - `tests/`
- **Application runtime zone** (outside `verify.py` AST scan, isolated in `.venv/`):
  - `src/cad_jarvis/` — permitted to use third-party Python packages (`Pillow`, `trimesh`, WebSocket/MCP libraries) once Stage 3+ begins.

### Target Runtime Data Flow (Contours B -> C -> D)
1. User issues a parametric design request (text or Push-to-Talk voice) to Contour B (`prompts/cad_system.md`).
2. Contour B emits/updates parametric OpenSCAD (`BOSL2`) code in `workspace/` and invokes Contour C.
3. Contour C runs `openscad.com --backend=manifold` with explicit timeout to produce temporary artifacts in `workspace/build/` (`*.stl`, `*.3mf`, preview PNGs), validates mesh integrity (`trimesh` in later stages), and returns structured diagnostics.
4. Contour D (Three.js + WebSocket) reloads the rendered STL in the browser; rendered preview images feed back into Contour B's Vision Loop for geometry verification.

### Windows 11 Host Notes (Verified in Stage 2)
- `openscad.com` (OpenSCAD Nightly `2026.12.08`, Manifold `3.5.5`) is installed at `C:\Program Files\OpenSCAD (Nightly)\openscad.com` and resolved via `PATH` (`scad_probe.py` priority: `OPENSCAD_BIN` -> `PATH` -> default Windows Nightly path; `openscad.exe` is rejected).
- `BOSL2` remains at `%USERPROFILE%\OneDrive\Документы\OpenSCAD\libraries\BOSL2` and resolves **natively** without setting `OPENSCADPATH` in OpenSCAD `2026.12.08`; `scad_probe.py` also provides automatic fallback discovery and Windows 8.3 short-path (`GetShortPathNameW`) support.
- OpenSCAD `2026.12.08` requires repeated `--summary=geometry --summary=bounding-box` flags (comma-separated yields `null` in `--summary-file`) and emits `WARNING:`/`ERROR:` diagnostics on `stdout` under Windows `openscad.com`.
- **Verified i5-10210U Benchmark (`workspace/examples/bench_enclosure.scad`, 80×50×24 mm, 2,206 facets, 1,097 vertices, `simple: true`):** `env-check` `885.77 ms`, cold `compile` `1053.38 ms`, warm `compile` `993.13 ms` (binary STL `110,384 B`), `render --view iso` (`512x512`) `1213.71 ms` (PNG `73,897 B`).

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
- **Code Mode First:** `default_active_servers = 0`. No MCP server may be enabled without `capability-forge` audit and explicit HITL approval (`mcp_install`).
- **HITL Gates:** `destructive_shell`, `production_deploy`, `secret_access`, `mcp_install`, `external_network_mutation` (including `git push`).

## 6. Decision Log (ADR Index)

- [000-template.md](decisions/000-template.md) — ADR template
- [001-initial-stack.md](decisions/001-initial-stack.md) — Initial CAD engine, tooling progression, prompt separation, and version control boundaries
- [002-scad-probe-cli-and-bosl2-benchmark.md](decisions/002-scad-probe-cli-and-bosl2-benchmark.md) — Stage 2 `scad_probe.py` Code-Mode CLI contract, OpenSCAD Nightly quirks, native OneDrive `BOSL2` resolution, and i5-10210U benchmark
