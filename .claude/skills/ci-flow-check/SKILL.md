---
name: ci-flow-check
description: Check what happens after Tessella runs in CI: the PR comment, the email, the drafts page, review links, the decisions file, and `tessella review` merging a run on a laptop. Use after a change to anything in src/tessella/ci, the decisions file, the board's Approve links, the review queue's download, or when a link, button or email behaves wrongly (for example points to localhost).
---

# CI flow check

CI is where Tessella meets other people: a teammate gets an email and a PR comment and must be
able to act on them without Tessella running on their machine. Most past complaints came from
here (links to `localhost`, buttons that recorded a decision in the wrong place, drafts with no
Allure link).

## The rules to prove

1. **No link to localhost** in the email, the drafts page, the PR comment or the CI summary. A
   laptop's address is no link for anyone else. Only a team's own `ci.queue_url` gets
   review links, and there a GET only shows a confirmation; the POST records the decision.
2. **Reading is plain, deciding is deliberate.** The drafts page has no scripts and loads
   nothing. Approve opens Jira's prefilled Create page (plain text, the `tessella-<signature>`
   label, needs `jira.project_id` and `jira.issue_type_id`); other decisions open GitHub's
   new-file page for one file in `tessella-decisions/`.
3. **Every draft links to its own test in the Allure report** of the run (a single-file
   report's uid, found in the very file being linked).
4. **Untrusted text stays inert** in comments and emails (no links, images or @mentions from
   a test title; HTML escaped).
5. **A run link is the permission for one download**: https, a known CI host or `network.allow`,
   and a token goes only to that provider's own hosts. `/review` never downloads on a GET.
6. **Nothing fails the build.** `ci`, `drafts` and `notify` always exit 0.
7. **A review import merges safely**: twice is the same as once; screenshots are copied in or
   dropped, never pointed at paths on this machine.

## Run

```bash
venv/bin/pytest -q tests/test_ci_comment.py tests/test_review.py tests/test_ship.py tests/test_ticket_visibility.py
```

Then try it for real with a fake run folder (a copy of a CI export from `tessella snapshot`):

```bash
venv/bin/tessella snapshot /tmp/run-copy                       # what CI publishes
venv/bin/tessella drafts --help                                 # then write the page and open it
grep -n "localhost\|127.0.0.1" <the generated page or email>    # must print nothing
```

Open the generated drafts page in the browser (see `dashboard-check`) and click each button:
it must open Jira or GitHub, never `127.0.0.1`.

## Report

Per rule: proven by a test, proven by hand, or not covered (and then write the test).
