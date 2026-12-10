# ADR-001: Initial Stack, Tooling Progression, and Operational Boundaries

- **Status:** Accepted
- **Date:** 2026-12-11
- **Deciders:** CAD-Jarvis Lead Systems Engineer & Project Owner

## Context

CAD-Jarvis is a voice-driven parametric CAD assistant with a Vision Loop for FDM/SLA 3D printing running on a constrained Windows 11 laptop (Intel Core i5-10210U, **7.83 GB** available RAM). To remain responsive during interactive modeling, the active production runtime (with the Antigravity IDE closed) must stay **under 1 GB RAM** while producing watertight, printable geometry quickly (< 2 s for typical parametric previews).

At the same time, the repository is governed by `project-seed`, which enforces a zero-external-dependency stdlib boundary on `.seed/`, `.agents/tools/`, and `tests/`, Code-Mode-first capability growth, strict HITL security gates, and clean separation between development governance and application runtime.

## Decision

1. **Geometry Engine — OpenSCAD Development Snapshot (Manifold) + BOSL2:**
   - Standardize on headless `openscad.com --backend=manifold` (OpenSCAD Nightly/Development Snapshot) paired with the `BOSL2` library for mechanical/printable primitives, chamfers, fillets, and attachments.
   - Strictly forbid launching OpenSCAD GUI (`openscad.exe`) in automation and forbid `minkowski()` in generated `.scad` code (use `BOSL2` rounding/chamfer/offset primitives instead) to prevent CPU stalls and RAM spikes on i5-10210U.

2. **Tooling Progression — Code-Mode CLI -> `capability-forge` Audit -> Local MCP Server:**
   - Start with zero active MCP servers (`default_active_servers = 0`).
   - Build initial CAD diagnostics and wrappers as Python stdlib Code-Mode CLI tools in `.agents/tools/` implementing `--describe`.
   - Before introducing runtime MCP capabilities, audit the design using `.agents/skills/capability-forge/` against `.seed/policies/security.json` and obtain HITL approval (`mcp_install`), then implement the local Python MCP server inside `src/cad_jarvis/` (isolated in `.venv/` with `Pillow`/`trimesh`).

3. **Prompt & Contour Separation — Contour A vs. Contour B:**
   - Keep development/agent-governance instructions strictly in Contour A (`AGENTS.md` and `.seed/`), which is closed during production CAD use.
   - Store production CAD modeling, printability, and Vision Loop instructions separately in Contour B (`prompts/cad_system.md`) so runtime context stays focused and independent of repository tooling rules.

4. **Version Control Separation — Code Git vs. Local 3D Scene Rollbacks:**
   - Use the primary Git repository (`https://github.com/ollollo/CAD-Jarvis.git`, Conventional Commits, `main` + feature branches) exclusively for source code, prompts, policies, tests, and documentation.
   - Exclude heavy binary meshes (`*.stl`, `*.3mf`) and temporary renders (`workspace/build/`) via `.gitignore`, keeping local 3D modeling rollback snapshots isolated inside `workspace/`.

## Alternatives Considered

1. **OpenSCAD Stable 2021.01 (CGAL backend):** Rejected because CGAL boolean operations are orders of magnitude slower and more memory-intensive than Manifold, breaking interactive Vision Loop latency on i5-10210U.
2. **Blender (`bpy`) as Primary CAD Engine:** Rejected because Blender's memory footprint, mesh-first workflow, and heavier runtime dependencies exceed the `< 1 GB` RAM budget and complicate deterministic engineering-grade parametric tolerances compared to OpenSCAD + `BOSL2`.
3. **Immediate MCP-First Architecture:** Rejected because adding unverified MCP servers upfront inflates context tokens, violates `project-seed` Code-Mode-first policy, and delays validating core Windows `openscad.com` + `BOSL2` execution.
4. **Committing 3D Modeling Iterations Directly to Code Git:** Rejected because frequent `.scad` experimentation and binary `.stl`/`.3mf` artifacts bloat repository size and obscure software history.

## Consequences

- **Positive:**
  - Fast, watertight manifold boolean evaluation within the `< 1 GB` runtime RAM ceiling.
  - Full compliance with `project-seed` AST stdlib checks (`.seed/`, `.agents/tools/`, `tests/`) while keeping `src/cad_jarvis/` free to use `Pillow` and `trimesh` in `.venv/`.
  - Clean separation of concerns between dev governance (`AGENTS.md`), runtime CAD prompting (`prompts/cad_system.md`), and user scene iterations (`workspace/`).
- **Negative / Trade-offs:**
  - Depends on a Nightly OpenSCAD build rather than an older stable release; CLI flags and Windows `PATH` / OneDrive `Documents` (`OPENSCADPATH`) resolution must be explicitly probed and handled in Stage 2.
  - Banning `minkowski()` requires prompting Contour B reliably to use `BOSL2` rounding/fillet helpers instead.
- **Follow-ups:**
  - Add `C:\Program Files\OpenSCAD (Nightly)` to Windows `PATH` (or support explicit binary path resolution in Stage 2 `scad_probe.py`).
  - Implement `.agents/tools/scad_probe.py --describe` in a `feat/scad-probe` branch and benchmark `BOSL2` compilation under 2 seconds.
