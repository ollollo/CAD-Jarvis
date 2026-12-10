# ADR-003: Lightweight `cad_jarvis` Core, Pure-Stdlib STL Audit, and STL-Proxy Vision Loop

- **Status:** Accepted
- **Date:** 2026-12-11
- **Deciders:** CAD-Jarvis Lead Systems Engineer & Project Owner

## Context

Following [ADR-002](002-scad-probe-cli-and-bosl2-benchmark.md), Stage 3 builds the application CAD core (`src/cad_jarvis/`) in an isolated `.venv` before introducing any MCP server or LLM integration.

Three operational constraints shaped the Stage 3 design on the target Windows 11 host (Intel Core i5-10210U, 7.83 GB RAM, `< 1 GB` runtime RAM budget):
1. **Dependency & RAM footprint:** Pulling `trimesh`, `numpy`, and `scipy` just to validate binary STL geometry and bounding boxes adds heavy native dependencies, wheel compatibility risk on Python 3.14, and unnecessary baseline RAM.
2. **4-view Vision Loop latency:** Rendering 4 orthographic views (`iso`, `front`, `top`, `right`) directly from a `BOSL2` `.scad` file re-parses `BOSL2` and re-evaluates CSG geometry 4 separate times (`~2.65 s` even with 2 parallel workers).
3. **Stdlib governance boundary:** `.seed/scripts/verify.py` enforces zero external imports across `.seed/`, `.agents/tools/`, and `tests/`. Application tests importing `PIL` (`Pillow`) must remain cleanly separated from `tests/`.

## Decision

1. **Minimal Dependency Footprint (`Pillow` only, zero `trimesh`/`numpy`):**
   - `src/cad_jarvis/` uses `pyproject.toml` (`src`-layout) with **a single external dependency**: `Pillow` (`13.0.0`, installed strictly via prebuilt binary wheel `--only-binary=:all:` into `.venv` backed by official CPython `3.14.2`).
   - Replaced planned `trimesh`/`numpy` mesh validation with a 100% pure-stdlib single-pass binary STL auditor (`src/cad_jarvis/mesh_audit.py`) using `struct.iter_unpack("<12fH", ...)`, quantized vertex deduplication (`round(coord, 5)`), edge-incidence counting (`boundary_edges`, `non_manifold_edges`), signed tetrahedral volume (`inverted_normals`, `volume_cm3`), and Union-Find connected-component counting (`shell_count`).

2. **Modular 4-File CAD Core (`<= 300` lines per module):**
   - `src/cad_jarvis/scad_runner.py`: Headless `openscad.com` resolver (`OPENSCAD_BIN` -> `PATH` -> Windows Nightly default; rejects `openscad.exe`), `BOSL2` native + 8.3 `OPENSCADPATH` fallback, separate `--summary=geometry --summary=bounding-box` flags, dual-stream (`stdout` + `stderr`) diagnostic capture.
   - `src/cad_jarvis/mesh_audit.py`: Pure-stdlib single-pass binary STL integrity audit returning typed `BoundingBox` and `MeshAuditResult` dataclasses.
   - `src/cad_jarvis/vision_grid.py`: Compiles `.scad` to binary STL **once**, generates a minimal temporary `.scad` proxy using POSIX-normalized `import("<posix_stl_path>");` (plus Y-center `difference()` slice in `cutaway` mode), renders 4 views (`512×512`) in parallel via `ThreadPoolExecutor(max_workers=2)`, and stitches a labeled `1024×1024` `2×2` grid with `Pillow`.
   - `src/cad_jarvis/workspace_store.py`: Path-confined manager for `workspace/` (`params.scad`, `parts/*.scad`, `assembly.scad`, `build/`, `.snapshots/`) blocking path traversal (`..`), symlink escapes, invalid filenames (`^[a-z0-9_]+\.scad$`), and parameter code injection, with a 20-entry ring buffer of `.scad`-only text snapshots for `rollback(steps=N)`.

3. **Test Boundary (`tests/` vs `tests_app/`):**
   - Keep `tests/` strictly stdlib-only for `verify.py` and seed/CLI invariants.
   - Place application unit and live integration tests in `tests_app/` (standard `unittest`, executed via `.venv\Scripts\python.exe -m unittest discover -s tests_app -p "test_*.py" -v`).

4. **Empirical i5-10210U Benchmark (`workspace/examples/bench_enclosure.scad`):**
   - **STL-proxy 4-view (`assembly`, `max_workers=2`):** compile `1007.75 ms`, render `722.23 ms`, stitch `94.95 ms`, total `2005.09 ms`.
   - **STL-proxy 4-view (`cutaway`, `max_workers=2`):** compile `941.51 ms`, render `698.83 ms`, stitch `45.49 ms`, total `1888.77 ms`.
   - **Direct `.scad` 4-view baseline (`max_workers=2`):** render `2647.04 ms` -> **3.67× speedup** (`assembly`) and **3.79× speedup** (`cutaway`).
   - **Pure-stdlib STL audit:** `2,206` triangles (`110,384 B`), `29.8731 cm³`, `boundary_edges=0`, `non_manifold_edges=0`, `shell_count=1`, `is_watertight=True`, exact `80.0 × 50.0 × 24.0 mm` bounding-box match with `summary.json`.
   - **Peak Python process memory:** `35.21 MB` working set (`GetProcessMemoryInfo`), `1.58 MB` traced Python heap (`tracemalloc`).

## Alternatives Considered

1. **Using `trimesh` + `numpy` + `scipy` for mesh audit:** Rejected due to much higher RAM footprint, multi-package binary wheel footprint on Python 3.14, and unnecessary complexity when single-pass `struct` covers binary STL watertightness, volume, bounding box, and shell count accurately.
2. **Rendering 4 views directly from `.scad` without an STL proxy:** Rejected because re-evaluating `BOSL2` four times is `~3.7×` slower (`2.65 s` vs `0.70–0.72 s`).
3. **Putting `src/cad_jarvis/` tests inside `tests/`:** Rejected because `.seed/scripts/verify.py` AST-scans `tests/` for stdlib-only compliance.

## Consequences

- **Positive:**
  - Full compile + watertight audit + 4-view labeled `1024×1024` Vision Loop grid runs in `~1.9–2.0 s` with only `~35 MB` Python process RSS on i5-10210U.
  - Zero native scientific-stack dependency bloat; `Pillow` binary wheel works cleanly on Windows CPython 3.14.
  - Clean separation between governance tests (`tests/`) and application tests (`tests_app/`).
- **Negative / Trade-offs:**
  - `mesh_audit.py` targets binary STL exclusively (ASCII STL is intentionally rejected; OpenSCAD always compiles with `--export-format=binstl`).
  - On Windows hosts with MSYS2 on `PATH`, `.venv` must be created via official CPython (`py -3.14 -m venv .venv`) rather than MSYS2 Python so `win_amd64` wheels resolve cleanly.
- **Follow-ups:**
  - Wrap `src/cad_jarvis/` behind a local OpenSCAD MCP server in Stage 4 via `capability-forge` after HITL approval (`mcp_install`).
