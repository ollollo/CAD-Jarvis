# Capability Audit Checklist

Complete every applicable item before registering a new Skill, Code Mode CLI tool, or MCP server in `.seed/capabilities.json`.

## A. Scope & Justification
- [ ] Confirmed no existing Skill or CLI in `.seed/capabilities.json` already covers this need.
- [ ] Confirmed Code Mode CLI was evaluated before proposing an MCP server.
- [ ] Documented clear inputs, outputs, and failure modes.

## B. Structural Invariants
- [ ] **Skill:** Placed strictly flat at `.agents/skills/<skill-name>/SKILL.md`.
- [ ] **Skill:** YAML frontmatter `name` matches `^[a-z0-9]+(-[a-z0-9]+)*$` and equals the folder name character-for-character.
- [ ] **Skill:** Concise `description` present; file size well under `24576` bytes (24 KB).
- [ ] **CLI Tool:** Implements `--describe` returning valid compact JSON (`name`, `version`, `description`, `arguments`, `returns`, `examples`) and exits `0`.
- [ ] **Core / Engine Compatibility:** Uses Python 3.11+ stdlib where possible; no surprise dependencies added to `.seed/`.

## C. Security & HITL (`.seed/policies/security.json`)
- [ ] Zero hardcoded API keys, tokens, passwords, or private keys in code, templates, or configs.
- [ ] All credentials referenced exclusively by environment variable name and documented in `.env.example`.
- [ ] External endpoints belong to `trusted_domains` or received explicit user sign-off.
- [ ] Destructive operations, network writes, or `mcp_install` require explicit HITL approval.
- [ ] Untrusted input is never interpolated into shell commands (`shell=True` avoided).

## D. Verification
- [ ] Registered in `.seed/capabilities.json`.
- [ ] Ran `python .seed/scripts/hydrate.py --sync-adapters` (in hydrated projects).
- [ ] Ran `python .seed/scripts/verify.py` and confirmed exit code `0`.
