"""Harness adapter protocol, shared context, and registry."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class AdapterContext:
    root: Path
    project_name: str
    harness: str
    model: str
    allow_proxy: bool
    capabilities: dict[str, Any]
    security_policy: dict[str, Any]
    model_profile: str


@dataclass(frozen=True)
class AdapterResult:
    written_files: list[str]
    ignored_paths: list[str]


class HarnessAdapter(Protocol):
    name: str

    def ignored_paths(self) -> list[str]:
        ...

    def compile(self, ctx: AdapterContext) -> AdapterResult:
        ...


def enabled_mcp_servers(capabilities: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = capabilities.get("mcp_servers") or {}
    active: dict[str, dict[str, Any]] = {}
    for name, cfg in raw.items():
        if isinstance(cfg, dict) and cfg.get("enabled", True):
            active[name] = cfg
    return active


def resolve_model_id(capabilities: dict[str, Any], harness: str, model_family: str) -> str:
    overrides = (capabilities.get("harness_overrides") or {}).get(harness) or {}
    defaults = overrides.get("default_models") or {}
    return str(defaults.get(model_family, model_family))


def get_adapter(harness: str) -> HarnessAdapter:
    from .antigravity import AntigravityAdapter
    from .claude_code import ClaudeCodeAdapter
    from .codex import CodexAdapter
    from .dsh import DshAdapter

    registry: dict[str, HarnessAdapter] = {
        "codex": CodexAdapter(),
        "claude-code": ClaudeCodeAdapter(),
        "antigravity": AntigravityAdapter(),
        "dsh": DshAdapter(),
    }
    if harness not in registry:
        raise ValueError(f"Unsupported harness: {harness!r}. Expected one of {sorted(registry)}")
    return registry[harness]
