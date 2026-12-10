---
name: {{SKILL_NAME}}
description: {{SKILL_DESCRIPTION}}
---

# {{SKILL_TITLE}}

## When to Use

- Trigger condition 1
- Trigger condition 2

## Inputs & Preconditions

- Required files, environment variables, or context needed before starting.

## Procedure

1. Inspect the relevant repository files and confirm assumptions.
2. Execute the minimal, deterministic sequence of actions.
3. Verify outputs against project invariants and tests.

## Guardrails

- Follow `.seed/policies/security.json` and request HITL confirmation for gated actions.
- Never hardcode secrets or edit generated harness adapters directly.

## Verification

```bash
python .seed/scripts/verify.py
```
