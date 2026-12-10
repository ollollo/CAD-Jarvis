# AGENTS.md — CAD-Jarvis

This repository was initialized from `project-seed`. Keep this file concise (`<= 24 KB`) and actionable.

## Source of Truth & Architecture

- **System architecture:** Read and maintain `docs/architecture.md`.
- **Architectural decisions:** Record significant choices as numbered ADRs in `docs/decisions/` using `docs/decisions/000-template.md` (via the `project-memory` skill).
- **Capabilities registry:** `.seed/capabilities.json` is the single source of truth for sandbox, approvals, skills, CLI tools, and MCP servers. Never edit generated harness adapter files manually; run `python .seed/scripts/hydrate.py --sync-adapters` instead.
- **Security policy:** Follow `.seed/policies/security.json`. Never commit secrets; reference environment variable names only and document them in `.env.example`.

## Capabilities & Lazy Context (Code Mode First)

- **Skills:** Stored flat in `.agents/skills/<skill-name>/SKILL.md` (`name` in YAML frontmatter MUST match directory name in kebab-case). Load skills on demand.
- **CLI Tools (Preferred):** Place reusable project automation in `.agents/tools/` with a mandatory `--describe` flag returning a compact JSON contract.
- **MCP Servers (Last Resort):** Keep 0 unnecessary MCP servers enabled. Before adding any Skill, CLI tool, or MCP server, follow the `capability-forge` skill and its `audit-checklist.md`.

## Model Behavior Profile

<!-- SEED:MODEL_OVERLAY:START -->
### Model Overlay: Gemini
- Anchor every architectural or code claim to directly inspected repository files; never rely on memory alone.
- Keep context lean: load skills on demand from `.agents/skills/` and inspect CLI tools via `--describe` first.
- Make small, verifiable edits and run targeted checks immediately after each phase.
- Enforce strict schema and type fidelity across JSON, TOML, YAML, and CLI contracts.
- Avoid verbose narration; communicate decisions, diffs, and verification evidence concisely.
- Prefer stdlib-first Code Mode CLI tools in `.agents/tools/` over adding heavyweight MCP integrations.
- Check cross-platform path and encoding behavior (POSIX and Windows, UTF-8) when touching filesystem code.
- Respect `.seed/policies/security.json` HITL boundaries; never embed literal secrets in code or configs.
- Keep `docs/architecture.md` and `docs/decisions/` synchronized with implemented reality.
- Always execute `python .seed/scripts/verify.py` after changes and report exact command results.
<!-- SEED:MODEL_OVERLAY:END -->

## Project-Specific Rules

<!-- Add repository-specific build, test, style, and domain rules below. `--sync-adapters` preserves everything outside the SEED:MODEL_OVERLAY markers. -->

- Keep changes minimal, tested, and aligned with `docs/architecture.md`.

### CAD-Jarvis Invariants
- **Windows-First & Subprocess Safety:** Invoke OpenSCAD strictly via headless `openscad.com --backend=manifold` (never `openscad.exe` GUI). Use UTF-8 encoding, never pass `shell=True` to `subprocess`, and enforce an explicit `timeout` on every external process call. Forbid `minkowski()` in `.scad` code (use `BOSL2` primitives/roundings) to protect the i5-10210U CPU/RAM budget.
- **Stdlib Boundary & Code Mode:** Keep `.seed/`, `.agents/tools/`, and `tests/` 100% Python stdlib-only (verified by AST). Isolate third-party runtime dependencies (`Pillow`, `trimesh`) to `src/cad_jarvis/` inside `.venv/`. Maintain `default_active_servers = 0` unless an MCP server passes `capability-forge` audit and explicit HITL approval.
- **Git Hygiene & Security:** Use Conventional Commits and feature branches. Run `python .seed/scripts/verify.py` (and `python -m unittest discover -s tests -p "test_*.py" -v`) before every commit. Never run `git push` or destructive shell/git commands without explicit HITL confirmation. Never read, log, or stage `.env`, credentials, generated adapters (`.agents/rules/`, `.agents/mcp.json`), `workspace/build/`, `*.stl`, or `*.3mf`.
- **RAM & Memory Hygiene:** Target production runtime budget is `< 1 GB` RAM (with Antigravity closed on 7.83 GB host). Before ending a task or closing the chat, update `project-memory` (`docs/architecture.md` and `docs/decisions/`) whenever architecture, boundaries, or tooling decisions change.

## Definition of Done

Run verification before completing any task:

```bash
python .seed/scripts/verify.py
```
