# `project-seed`

A zero-dependency, cross-platform Git repository template for bootstrapping and maintaining AI-assisted engineering projects across **4 agent harnesses** (`codex`, `claude-code`, `antigravity`, `dsh`) and **4 model families** (`claude`, `gpt`, `gemini`, `grok`).

## Core Principles

- **Zero external dependencies:** All engine scripts in `.seed/`, starter tools in `.agents/tools/`, and tests in `tests/` use only the **Python 3.11+ standard library**.
- **Single source of truth:** `.seed/capabilities.json` defines sandbox policies, approvals, skills, CLI tools, and MCP servers. Harness-specific files are compiled on demand by `hydrate.py` and kept in `.gitignore`.
- **Code Mode first:** Ships with **0 active MCP servers** by default. Prefer lightweight stdlib CLI tools under `.agents/tools/` exposing a compact `--describe` JSON contract.
- **Flat, discoverable skills:** All skills live flat in `.agents/skills/<skill-name>/SKILL.md` with strict kebab-case YAML frontmatter for universal auto-discovery.
- **Compact context & security:** `verify.py` enforces `<= 24 KB` per rule file, AST-verified stdlib-only core scripts, secret scanning, and schema validation.

## Compatibility Matrix

| Harness | Native Models | Proxy Models (`--allow-proxy`) | Compiled Adapter Artifacts (gitignored) |
| :--- | :--- | :--- | :--- |
| `codex` | `gpt` | `claude`, `gemini`, `grok` | `.codex/config.toml` |
| `claude-code` | `claude` | `gpt`, `gemini`, `grok` | `CLAUDE.md`, `.claude/settings.json`, `.mcp.json`, `.claude/skills/` |
| `antigravity` | `gemini`, `claude` | `gpt`, `grok` | `.agents/rules/project-seed.md`, `.agents/mcp.json` |
| `dsh` | `claude`, `gpt`, `gemini`, `grok` | *(all native)* | `.dsh/config.yaml` |

## Quickstart

### 1. Create a new project from `project-seed`
Clone or use this repository as a GitHub template, then copy `.env.example` to `.env` (keep `.env` untracked).

### 2. Validate compatibility & hydrate
```bash
# Check a (harness, model) pair
python .seed/scripts/compat.py --harness codex --model gpt

# Hydrate the project in-place
python .seed/scripts/hydrate.py --project-name "my-service" --harness codex --model gpt

# Or use a non-native model through a proxy
python .seed/scripts/hydrate.py --project-name "my-service" --harness codex --model claude --allow-proxy
```

### 3. Verify Definition of Done
```bash
python .seed/scripts/verify.py
```

### 4. Re-sync adapters or switch harness/model safely
`--sync-adapters` is idempotent: it refreshes only the compiled adapters, the `SEED:MODEL_OVERLAY` block in `AGENTS.md`, and the `SEED:ADAPTERS` block in `.gitignore` without touching project code, `docs/architecture.md`, or `.git/`.

```bash
python .seed/scripts/hydrate.py --sync-adapters
python .seed/scripts/hydrate.py --sync-adapters --harness antigravity --model gemini
```

### 5. Pull upstream template updates
```bash
# Preview unified diffs (dry-run by default)
python .seed/scripts/sync_seed.py --source /path/to/project-seed

# Apply upstream updates (protected project files are never overwritten)
python .seed/scripts/sync_seed.py --source /path/to/project-seed --apply
```

## Testing

```bash
python .seed/scripts/verify.py
python -m unittest discover -s tests -p "test_*.py" -v
```

## License

[MIT](LICENSE)
