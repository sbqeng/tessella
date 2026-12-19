---
name: ticket-field
description: Add or change a required field of the bug ticket drafts (description, steps, actual, expected, environment, root cause, suggested fix, screenshots) across everything that has to agree. Use whenever someone wants a new field in a ticket, a field renamed, or a fallback text changed.
---

# Ticket field

The ticket's required fields (CLAUDE.md, "Bug ticket drafts") come from the model, are held in
the verdict, assembled into the draft, rendered into the body that is filed, and shown in the
dashboard. A field added in one place and not the others silently disappears. Never ship a
draft that drops a field: fall back to an explicit "Not available" or "Not determined by the
model." instead of an empty value.

## The places (all of them)

1. `verdict/prompts.py`: ask the model for it, in the second call of the two-step verdict
   (`TicketFields`) **and** in `FullVerdict` for the one-step path.
2. `models.Verdict` (the model's answer) and `models.Draft` (the ticket) hold it.
3. `draft/ticket.py`: `ticket()` fills the draft with a deterministic fallback; `render()`
   puts it in the body that is filed to Jira or GitHub.
4. `report/template.html` (and the code that feeds it in `report/`): the failure panel shows it.
5. `CLAUDE.md`: add it to the list of required fields.
6. Editing a draft in the dashboard keeps working (`queue/cases.py` edit and undo routes, and
   `keep_edits` in `draft/ticket.py`, which stops a re-run overwriting a reviewer's words): the
   field is editable and "undo edits" restores it.

## Tests

- A verdict without the field gets the explicit fallback in the draft and in the body.
- A verdict with it shows it in the body and in the dashboard panel.
- Existing stored drafts (without the field) still load: give the model field a default.

## Check

```bash
venv/bin/pytest -q tests/test_draft_edit.py tests/test_ticket_visibility.py tests/test_review.py
venv/bin/python .claude/skills/ticket-draft-check/check_drafts.py   # after a triage
```

Then run the `demo-cycle` skill once: a real model must produce the field often enough that the
fallback is the exception.
