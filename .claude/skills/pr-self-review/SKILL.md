---
name: pr-self-review
description: Review a pull request (or the current branch) as a skeptical colleague would, run every check, and leave plain-English findings as comments or a list, then fix what is wrong. Use when asked to review a PR, to "check what could be fixed", or before declaring a pull request ready.
---

# PR self-review

A review that only says "looks good" is worthless. This one reads the diff, runs the checks,
and reports what is wrong in words a person new to the code understands.

## 1. Understand the change

- `git fetch origin master` then `git diff --merge-base origin/master --stat` and read the diff,
  file by file. Read the whole function around each changed hunk.
- What is the PR for? Does the title and description say so? Is it one change or three?
- Is the branch behind what the author has locally? (`git log origin/<branch>..<branch>`)

## 2. Run the checks

```bash
venv/bin/python .claude/skills/pre-push/pre_push.py        # tests, quality, security gate, bandit, pip-audit, guards
```

Then the judged skills for what the diff touches: `pr-quality` (the 12-point scale),
`plain-english-review`, `security-gate`, and, depending on the change, `coverage-sweep`,
`ticket-draft-check`, `ci-flow-check`, `jira-dedup-check`, `dashboard-check`.

## 3. Look for what the scripts cannot see

- **Correctness:** edge cases, empty input, a failure halfway, running twice, running offline.
- **Product behaviour:** does a user see something different? Is it in the README?
- **Missing tests:** every behaviour change has a test that fails without it.
- **Deleted code:** was it really dead? Was it a planned feature (`planned-markers`)?
- **Surprises:** an edited `tessella.yaml`, a new dependency, a changed default, a new port.

## 4. Report

For each finding: `file:line`, what is wrong, why it matters, the fix, and a severity (must
fix / should fix / nit). Start with a one-line verdict. If it is clean, say what you checked.

## 5. Leave the comments

`gh` is not installed on this machine. Post comments through GitHub's website in the owner's
Chrome (only after they approve opening the page and posting), or give the owner the text to
post. Nothing is posted, merged or pushed without their say-so. Set a textarea's value with
script rather than typing, because the editor auto-continues Markdown lists and corrupts text,
and check the preview before posting.
