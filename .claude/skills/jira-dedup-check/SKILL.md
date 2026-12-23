---
name: jira-dedup-check
description: Check that Tessella finds the Jira (or GitHub) tickets it already filed, never files the same failure twice, and survives the board being unreachable. Use after a change to the board code, approval or filing, recall, duplicate search or housekeeping, and whenever tickets appear twice or a duplicate was not found.
---

# Jira dedup check

The rules (CLAUDE.md, "Jira recall and dedup"): every Tessella-filed issue carries a
`tessella-<signature>` label; approving first searches that label and links to an existing
match; a deleted ticket sends its failure back to the queue; every board call fails open (an
unreachable board never blocks, and doubt never re-files).

## Read-only checks (safe to run any time)

```bash
venv/bin/tessella doctor --board          # settings, token, network, sign-in, project, issue type, link-back, duplicate search
venv/bin/pytest -q tests/test_jira.py tests/test_board_port.py tests/test_housekeeping.py
```

`doctor --board` only reads. For every ticket Tessella filed it says whether approving that
failure again would **link back** to it, and whether duplicate search lists it.

## What each situation must do

| Situation | Must happen |
|---|---|
| Same failure approved twice | the second links to the first ticket; no new ticket |
| Jira unreachable at approval | the approval is stored as pending and filed by the next housekeeping round; nothing is lost or filed twice |
| A ticket was deleted on the board | its failure returns to the queue after the next triage or housekeeping check (a hard 404 only) |
| A near-duplicate exists | listed as "possible duplicate" or "probably on the board"; never "already on the board" and never skipped |
| No board configured | triage works; an approval is recorded, and filed once a board is set up |
| GitHub as the board | files only; it cannot look tickets up, so none of the recall steps apply |

## Never

- File to a real board from a check. The checks above read; filing needs the user's approval.
- Print or ask for the token. Only the name of the environment variable appears anywhere.

## If a duplicate slipped through

Find which case failed: the label missing on the ticket, a changed signature (a clustering
change alters signatures, so old approvals stop matching), or a search that failed open. Write
the test first, then fix.
