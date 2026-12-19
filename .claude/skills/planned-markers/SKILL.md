---
name: planned-markers
description: Keep features that are planned but not built clearly marked (PLANNED in a docstring, TODO(area) comment) instead of deleting them, and find unbuilt code that is not marked. Use when you find a stub or unused code that looks unfinished, before deleting anything that seems unused, and when listing what is on the roadmap.
---

# Planned markers

The owner's rule: code for a feature that is planned but not built **stays**, and says so, so a
reader never mistakes a stub for a working feature and nobody deletes it as dead code. Dead
code that is *not* planned is deleted in the same change that makes it unused (YAGNI).

## How to mark

- A module or function that is not built or not wired in yet: a docstring that starts
  `PLANNED, not built yet:` (or `PLANNED, not used yet:`) and says **what will use it**.
- Next to it, a comment `# TODO(<area>): <the next step>`. Areas in use: `probe`, `approval`, `v1`.
- Documentation and the CLI say it too: a command that does not work yet says "Planned, not
  built yet" in its help and output (see `tessella export`), and the README lists it as planned.
- The result is never presented as a finding or a feature: a planned mutation is not a result.

## Run

```bash
venv/bin/python .claude/skills/planned-markers/planned.py
```

It prints every marker (the roadmap in code) and any function that says it is unbuilt (its
docstring says "not built" or "not implemented", or it raises `NotImplementedError`) without a
planned marker in its own text or its module docstring. Exit 1 means there are unmarked stubs.

## Deciding what to do with code that looks unused

| It is | Do |
|---|---|
| on the owner's plan (probe replay, per-call approval, the html and vectors extras, ...) | keep it, mark it |
| not on any plan, with no caller and no test | delete it |
| unsure | ask the owner; do not guess in either direction |

When a planned feature gets built, remove its marker in the same change and add the tests.
