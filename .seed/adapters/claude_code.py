"""Claude Code harness adapter: compiles CLAUDE.md, .claude/settings.json, .mcp.json, and .claude/skills/."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from . import AdapterContext, AdapterResult, enabled_mcp_servers, resolve_model_id


class ClaudeCodeAdapter:
    name = "claude-code"

    def ignored_paths(self) -> list[str]:
        return ["/CLAUDE.md", "/.claude/", "/.mcp.json"]

    def _mirror_skills(self, root: Path, mirror_rel: str) -> list[str]:
        src_skills = root / ".agents" / "skills"
        dst_skills = root / mirror_rel
        if dst_skills.exists():
            shutil.rmtree(dst_skills)

        written: list[str] = []
        if not src_skills.is_dir():
            return written

        dst_skills.mkdir(parents=True, exist_ok=True)
        for skill_dir in sorted(src_skills.iterdir()):
            if not skill_dir.is_dir():
                continue
            target_dir = dst_skills / skill_dir.name
            shutil.copytree(skill_dir, target_dir)
            for item in sorted(target_dir.rglob("*")):
                if item.is_file():
                    written.append(item.relative_to(root).as_posix())
        return written

    def _build_bridge(self, ctx: AdapterContext, model_id: str) -> str:
        skills = [s["name"] for s in (ctx.capabilities.get("skills") or []) if isinstance(s, dict) and "name" in s]
        tools = [t["path"] for t in (ctx.capabilities.get("tools") or []) if isinstance(t, dict) and "path" in t]
        skills_list = ", ".join(f"`{name}`" for name in skills) if skills else "none"
        tools_list = ", ".join(f"`{path}`" for path in tools) if tools else "none"
        routing = "proxy (`--allow-proxy`)" if ctx.allow_proxy else "native"

        return (
            f"# CLAUDE.md — Generated Adapter Bridge ({ctx.project_name})\n\n"
            "> **Generated file:** Compiled by `project-seed` (`.seed/adapters/claude_code.py`). "
            "Do not edit manually; update `AGENTS.md` or `.seed/capabilities.json` and run "
            "`python .seed/scripts/hydrate.py --sync-adapters`.\n\n"
            "## Primary Instructions\n\n"
            "- Read and follow root `AGENTS.md` as the primary contract for this repository.\n"
            "- Read `docs/architecture.md` before changing module boundaries.\n"
            "- Follow `.seed/policies/security.json` (never commit secrets; respect HITL gates).\n\n"
            "## Active Runtime Profile\n\n"
            f"- **Harness:** `claude-code`\n"
            f"- **Model Family:** `{ctx.model}` (`{model_id}`, routing: {routing})\n"
            f"- **Mirrored Skills (`.claude/skills/` <- `.agents/skills/`):** {skills_list}\n"
            f"- **Code Mode CLI Tools (`--describe`):** {tools_list}\n"
        )

    def compile(self, ctx: AdapterContext) -> AdapterResult:
        overrides = (ctx.capabilities.get("harness_overrides") or {}).get(self.name) or {}
        bridge_rel = str(overrides.get("bridge_file", "CLAUDE.md"))
        settings_rel = str(overrides.get("settings_file", ".claude/settings.json"))
        mcp_rel = str(overrides.get("mcp_file", ".mcp.json"))
        mirror_rel = str(overrides.get("mirror_skills_dir", ".claude/skills"))

        sandbox = ctx.capabilities.get("sandbox") or {}
        approval = ctx.capabilities.get("approval") or {}
        model_id = resolve_model_id(ctx.capabilities, self.name, ctx.model)

        written: list[str] = []

        # 1. CLAUDE.md bridge
        bridge_path = ctx.root / bridge_rel
        bridge_path.write_text(self._build_bridge(ctx, model_id), encoding="utf-8", newline="\n")
        written.append(bridge_path.relative_to(ctx.root).as_posix())

        # 2. .claude/settings.json
        settings: dict[str, Any] = {
            "model": model_id,
            "permissions": {
                "defaultMode": str(approval.get("policy", "on-request")),
                "requireHumanApprovalFor": list(approval.get("require_hitl_for", [])),
            },
            "sandbox": {
                "mode": str(sandbox.get("mode", "workspace-write")),
                "network": str(sandbox.get("network", "restricted")),
                "writableRoots": list(sandbox.get("writable_roots", ["."])),
            },
            "envRefs": {
                "proxyBaseUrlEnv": str(overrides.get("proxy_base_url_env", "SEED_PROXY_BASE_URL")),
                "proxyApiKeyEnv": str(overrides.get("proxy_api_key_env", "SEED_PROXY_API_KEY")),
            }
            if ctx.allow_proxy
            else {},
        }
        settings_path = ctx.root / settings_rel
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8", newline="\n")
        written.append(settings_path.relative_to(ctx.root).as_posix())

        # 3. .mcp.json
        mcp_servers: dict[str, Any] = {}
        for server_name, cfg in enabled_mcp_servers(ctx.capabilities).items():
            mcp_servers[server_name] = {
                "command": str(cfg["command"]),
                "args": list(cfg.get("args", [])),
                "envRefs": list(cfg.get("env_refs", [])),
            }
        mcp_path = ctx.root / mcp_rel
        mcp_path.parent.mkdir(parents=True, exist_ok=True)
        mcp_path.write_text(json.dumps({"mcpServers": mcp_servers}, indent=2) + "\n", encoding="utf-8", newline="\n")
        written.append(mcp_path.relative_to(ctx.root).as_posix())

        # 4. Deterministic mirror of flat skills into .claude/skills/
        written.extend(self._mirror_skills(ctx.root, mirror_rel))

        return AdapterResult(written_files=written, ignored_paths=self.ignored_paths())
