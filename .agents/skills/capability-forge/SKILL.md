---
name: capability-forge
description: Search, audit, scaffold, and register Skills, Code Mode CLI tools, or MCP servers safely.
---

# Capability Forge

Use this skill whenever the project needs a new repeatable workflow, external API wrapper, or tool integration.

## 1. Decision Order (Code Mode First)

Always pick the lightest mechanism that solves the problem:

1. **Reuse existing:** Inspect `.seed/capabilities.json`, `.agents/skills/`, and `.agents/tools/` (run `--describe` on candidate tools).
2. **Code Mode CLI tool (default choice for APIs/data/automation):** Create a Python 3.11+ CLI under `.agents/tools/<tool_name>.py` from `templates/api-cli.tmpl.py`. It MUST support `--describe` returning a compact JSON contract.
3. **Skill (for multi-step reasoning, checklists, or domain conventions):** Create `.agents/skills/<skill-name>/SKILL.md` (strictly flat, kebab-case) from `templates/skill.tmpl.md`.
4. **MCP Server (last resort only):** Only when persistent stateful sessions, streaming subscriptions, or host-managed tool routing cannot be cleanly handled by a CLI. Scaffold from `templates/mcp-server.tmpl.py` and request explicit human approval (`mcp_install` HITL gate).

## 2. Security & Quality Audit (Mandatory)

Before adding or activating any capability (new or third-party):

1. Read `.seed/policies/security.json` and `audit-checklist.md` in this skill folder.
2. Verify all domains against `trusted_domains` (or ask the user before introducing a new external domain).
3. Ensure zero hardcoded secrets — read credentials strictly via `os.environ` and document variable names in `.env.example`.
4. Confirm least-privilege sandbox and approval boundaries.

## 3. Registration & Sync Workflow

1. Write the new Skill, CLI tool, or MCP server using the matching file in `templates/`.
2. Register the capability in `.seed/capabilities.json` (`skills`, `tools`, or `mcp_servers`).
3. Recompile harness adapters cleanly:
   ```bash
   python .seed/scripts/hydrate.py --sync-adapters
   ```
4. Verify all invariants pass:
   ```bash
   python .seed/scripts/verify.py
   ```
5. Never hand-edit generated harness files (`.codex/`, `CLAUDE.md`, `.claude/`, `.mcp.json`, `.agents/rules/`, `.agents/mcp.json`, `.dsh/`).
