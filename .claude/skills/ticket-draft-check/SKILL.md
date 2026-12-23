---
name: ticket-draft-check
description: Check the bug ticket drafts Tessella produced (all required fields filled, screenshots present, no unrelated failures merged, triage says per failure whether it is already on the board or new). Use after any triage run, after a change to the ticket, verdict or clustering code, and before approving drafts in a demo or release.
---

# Ticket draft check

CLAUDE.md lists the fields every draft must carry: description, steps to reproduce, actual
result, expected result, environment, suspected root cause, suggested fix, screenshots. A draft
that silently drops one is a bug in Tessella. This skill checks the drafts of the latest run.

## Run it

```bash
venv/bin/python .claude/skills/ticket-draft-check/check_drafts.py            # the demo shop's database
venv/bin/python .claude/skills/ticket-draft-check/check_drafts.py path/to/tessella.sqlite
```

It reports **problems** (exit 1) and **notes**:

| Finding | Meaning |
|---|---|
| PROBLEM: a field is empty | the draft lost a required field |
| PROBLEM: no draft | a bug or flaky verdict with no draft (they always get one) |
| PROBLEM: screenshot missing | the draft names an image that is not on disk |
| PROBLEM: cluster joins different test files | probably unrelated failures that share a signature, so they share one verdict |
| note: a field says "Not available" / "Not determined by the model." | allowed fallback, but look: was the information really missing? |

## Then read, because a script cannot judge sense

1. Read the triage summary: every failure must say either **already on the board as KAN-x** or
   **new, drafted** (or "your call" with no draft for environment, test data and unknown).
2. Open two drafts. Does the root cause match the failure? Are the steps something a person
   could follow? Is the suggested fix concrete (where and how), not "investigate"?
3. Check redaction: no token, cookie, password or email in the body or the screenshots.
4. When a field falls back too often, fix the prompt (`verdict/prompts.py`) or the fallback in
   `draft/ticket.py`, not the check.

## Adding a required field

Use the `ticket-field` skill: it touches five places and a test.
