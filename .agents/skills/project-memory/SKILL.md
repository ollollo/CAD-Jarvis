---
name: project-memory
description: Maintain docs/architecture.md and record architectural decisions as numbered ADRs in docs/decisions/.
---

# Project Memory

Use this skill whenever a task changes system boundaries, data models, external dependencies, security posture, or harness/model configuration.

## 1. Updating `docs/architecture.md`

1. Read `docs/architecture.md` before modifying architecture-impacting code.
2. Keep sections factual and aligned with the actual repository tree — remove stale claims rather than appending contradictions.
3. Update the component table, data flow boundaries, and ADR index whenever a new module or decision lands.

## 2. Recording a New ADR

Create an ADR when a decision has lasting trade-offs (stack choice, storage engine, API contract, auth/security boundary, or capability architecture):

1. Inspect existing files in `docs/decisions/` and pick the next 3-digit sequence number (`001`, `002`, ...).
2. Name the file `docs/decisions/NNN-<kebab-case-slug>.md`.
3. Copy the structure of `docs/decisions/000-template.md` (`Status`, `Date`, `Deciders`, `Context`, `Decision`, `Alternatives Considered`, `Consequences`).
4. Link the new ADR from the Decision Log section of `docs/architecture.md`.

## 3. Superseding an Existing ADR

1. Never delete historical ADRs; change the old ADR's status to `Superseded by ADR-NNN`.
2. Reference the superseded ADR in the new ADR's `Context` section.

## 4. Verification

```bash
python .seed/scripts/verify.py
```
