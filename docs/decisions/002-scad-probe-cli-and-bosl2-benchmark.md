# ADR-002: Stage 2 `scad_probe.py` Code-Mode CLI and Windows BOSL2 Benchmark

- **Status:** Accepted
- **Date:** 2026-12-11
- **Deciders:** CAD-Jarvis Lead Systems Engineer & Project Owner

## Context

Following [ADR-001](001-initial-stack.md), Stage 2 required validating headless `OpenSCAD (Manifold) + BOSL2` execution on the target Windows 11 host (Intel Core i5-10210U, 7.83 GB RAM) via a stdlib-only Code-Mode CLI tool before introducing `.venv`, third-party Python dependencies (`Pillow`, `trimesh`), or a local MCP server in Stage 3.

Key uncertainties to resolve empirically:
1. Whether OpenSCAD Nightly (`2026.12.08`) can resolve `BOSL2` natively from the OneDrive-redirected Cyrillic path (`%USERPROFILE%\OneDrive\Документы\OpenSCAD\libraries\BOSL2`) without relocating the library or breaking user workflows.
2. Exact CLI behavior of OpenSCAD Nightly `2026.12.08` on Windows for `--backend=manifold`, `--hardwarnings`, `--summary`, `--summary-file`, and error/warning stream routing.
3. Real compilation and rendering latency on i5-10210U relative to the `< 2 s` interactive modeling target.

## Decision

1. **Implement `.agents/tools/scad_probe.py` (stdlib-only Code-Mode CLI):**
   - Registered in `.seed/capabilities.json` (`default_active_servers` remains `0`) and verified via `--describe` and AST stdlib inspection (`verify.py`).
   - Supports four modes returning structured JSON on `stdout` with non-zero exit codes on errors: `--describe`, `env-check`, `compile`, and `render`.
   - Enforces headless `openscad.com` only (explicitly rejecting `openscad.exe`), `shell=False`, `encoding="utf-8"`, `errors="replace"`, and explicit `timeout` (default `30 s`).

2. **OpenSCAD `2026.12.08` CLI Adaptations (Empirically Verified):**
   - Pass repeated `--summary=geometry --summary=bounding-box` flags rather than comma-separated `--summary=geometry,bounding-box`, because OpenSCAD `2026.12.08` writes `null` to `--summary-file` when given comma-separated summary categories.
   - Parse `WARNING:`, `DEPRECATED:`, and `ERROR:` lines from both `stderr` and `stdout`, because Windows `openscad.com` emits compiler diagnostics on `stdout` whereas POSIX builds emit them on `stderr`.

3. **BOSL2 Path Resolution Policy (Native-First + 8.3 Short-Path Fallback):**
   - Keep `BOSL2` at `OneDrive\Документы\OpenSCAD\libraries\BOSL2` (user decision).
   - Empirical check proved OpenSCAD `2026.12.08` natively includes `C:/Users/ollol/OneDrive/Документы/OpenSCAD/libraries` in its `OpenSCAD library path` and compiles `include <BOSL2/std.scad>` without setting `OPENSCADPATH`.
   - Retain zero-overhead native execution first, with automatic fallback discovery (`Documents`, `OneDrive\Документы`, `OneDrive\Documents`) and `GetShortPathNameW` 8.3 short-path conversion (`C:\Users\ollol\OneDrive\7496~1\OpenSCAD\LIBRAR~1`) if native include resolution fails on another host.

4. **Reference Benchmark (`workspace/examples/bench_enclosure.scad`):**
   - Parametric FDM enclosure using `BOSL2` `cuboid` (`rounding` + `chamfer`), corner bosses, and 4 M3 through-holes (`eps = 0.02`, zero `minkowski()`).
   - Verified i5-10210U results:
     - `env-check`: `885.77 ms` (`OpenSCAD 2026.12.08`, Manifold `3.5.5`, native `BOSL2`)
     - `compile` (cold): `1053.38 ms` | `compile` (warm): `993.13 ms`
     - Mesh output: binary STL `110,384 B`, `2,206` facets, `1,097` vertices, `simple: true`, bounding box `80.0 x 50.0 x 24.0 mm`
     - `render --view iso` (`512x512`): `1213.71 ms`, PNG `73,897 B`
     - Negative tests (`--hardwarnings` on syntax error and undefined variable warning): `ok: false`, exit code `1`, structured JSON diagnostics without tracebacks.

## Alternatives Considered

1. **Relocating `BOSL2` to an ASCII-only folder (e.g. `C:\OpenSCAD\libraries`):** Rejected per user preference and proven unnecessary since OpenSCAD `2026.12.08` resolves the OneDrive Cyrillic path natively while 8.3 fallback covers edge cases.
2. **Using `openscad.com --summary=geometry,bounding-box` literally:** Rejected after empirical verification showed OpenSCAD `2026.12.08` outputs `null` to `--summary-file` unless `--summary` options are passed separately.
3. **Writing Stage 2 directly with `trimesh`/`Pillow`:** Rejected to preserve the `project-seed` stdlib boundary and validate the OpenSCAD/Manifold foundation first.

## Consequences

- **Positive:**
  - Confirmed `< 1.1 s` compile and `~1.2 s` PNG render latency on i5-10210U with `Manifold + BOSL2`, leaving ample headroom for Stage 3 Vision Loop and `< 1 GB` RAM operation.
  - Cross-platform `unittest` suite (`tests/test_scad_probe.py`) passes on both Windows (with live smoke test) and Ubuntu CI (via mocks and `@unittest.skipUnless`).
- **Negative / Trade-offs:**
  - Relies on OpenSCAD Nightly JSON summary schema (`geometry.simple`, `geometry.bounding_box`), which should continue to be validated by Stage 3 `trimesh` checks for independent mesh integrity verification.
- **Follow-ups:**
  - Proceed to Stage 3 (`.venv`, `src/cad_jarvis/` runtime package, `Pillow`/`trimesh` geometry & Vision Loop helpers) only after HITL approval.
