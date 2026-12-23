---
name: coverage-sweep
description: Find code that no test ever runs (lines and branches), then write the missing tests or delete the code that can never happen. Use after a change, before a release, when asked "what tests are missing", or when you suspect dead branches, except blocks that never fire, or an if/elif that never acts.
---

# Coverage sweep

Untested code is either missing a test or dead. Both are problems: the first can break
unnoticed, the second makes the code harder to read. This skill finds both. It found, in one
sweep, that filing to GitHub, the GitHub board check, preflight, `forget` and `snapshot` were
never run by any test.

## 1. Measure

```bash
venv/bin/python .claude/skills/coverage-sweep/sweep.py                  # modules under 80%, and gaps in touched files
venv/bin/python .claude/skills/coverage-sweep/sweep.py --threshold 90
```

(Needs `coverage`, which the `dev` extra installs.) It runs the whole suite, so it takes about
a minute.

## 2. Decide for each gap

For every line, branch or `except` the touched files never run:

| What it is | What to do |
|---|---|
| Real behaviour a user relies on | Write a test that runs it (a failing path counts: network down, bad file, empty list) |
| An error handler for something that cannot happen here | Delete the handler: dead code and a hidden catch-all are worse than a crash that shows the bug |
| A branch whose condition can never be true | Delete the branch |
| A marked `PLANNED` feature | Leave it, check it is marked (see `planned-markers`) |
| Code that only runs against a real service (Jira, GitHub, a model) | Test it with `respx` (HTTP) or a replaced `llm._ask_model`; tests never call a real model or service |

## 3. Write the tests like the rest of the suite

A docstring that says what behaviour it proves; `tmp_path` for files; no real network; the
smallest input that reaches the branch. After adding a test for a bug fix, prove it fails
without the fix (stash the fix, run the test, restore).

## 4. Report

Coverage before and after, the tests added (with what each proves), the code deleted and why.
Aim for no touched file under 80% and no `except` block that no test reaches.
