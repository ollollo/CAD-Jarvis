# Bootstrap Prompt for New Projects

Copy and paste the prompt below into your agent (`codex`, `claude-code`, `antigravity`, or `dsh`) immediately after creating a repository from `project-seed`.

---

```text
You are initializing a new repository created from `project-seed`.

1. Ask me ONLY for missing parameters (or use values I already gave):
   - Project name (slug/title)
   - Target harness: `codex` | `claude-code` | `antigravity` | `dsh`
   - Target model family: `claude` | `gpt` | `gemini` | `grok`
   - Whether proxy routing (`--allow-proxy`) is enabled (default: false)
   - Short 2-3 sentence goal & tech stack for this project

2. Check compatibility and hydrate the repository in-place:
   python .seed/scripts/compat.py --harness <HARNESS> --model <MODEL> [--allow-proxy]
   python .seed/scripts/hydrate.py --project-name "<NAME>" --harness <HARNESS> --model <MODEL> [--allow-proxy]

3. Verify the hydrated baseline (must exit 0):
   python .seed/scripts/verify.py

4. Follow the newly generated root `AGENTS.md`:
   - Fill in `docs/architecture.md` with the initial system goals, components, and constraints.
   - Create `docs/decisions/001-initial-stack.md` from `docs/decisions/000-template.md` using the `project-memory` skill.
   - Prefer Code Mode CLI tools in `.agents/tools/` (with `--describe`) over adding MCP servers.
   - If a new capability is required, use the `capability-forge` skill and audit it against `.seed/policies/security.json`.

5. Re-run `python .seed/scripts/verify.py` and report:
   - Hydrated `(harness, model)` configuration and generated adapter paths
   - Verification output
   - Proposed first engineering milestone (stop for approval before writing feature code)
```
