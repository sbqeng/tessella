---
name: pre-push
description: Run every check that must be green before a push in one go (tests, the quality scale, the security gate, bandit, pip-audit) plus the repository's guard rails (no edited tessella.yaml, noreply commit emails, no personal email, no hint about the demo shop's defects, no localhost link in CI output). Use before every push, before opening or updating a pull request, and when someone asks "is this ready?".
---

# Pre-push

One command, one answer: is this branch safe to push? The user pushes (never push for them);
this skill tells them, and you, whether they can.

## Run it

```bash
venv/bin/python .claude/skills/pre-push/pre_push.py            # compared with origin/master
venv/bin/python .claude/skills/pre-push/pre_push.py --base HEAD~3
```

It prints one line per check and ends with `READY TO PUSH` or `NOT READY`.

| Check | What it proves |
|---|---|
| tests | `pytest` passes |
| quality | `measure.py --all` finds nothing (the `pr-quality` rules) |
| security gate | no dangerous pattern (`security-gate/gate.py`) |
| bandit, pip-audit | the same scans CI runs; shown as *skipped* if not installed, never as passed |
| no tessella.yaml edited | the user's own config was not changed (see `config-hands-off`) |
| commits use a noreply email | no commit carries a personal address |
| no personal email added | no `@gmail.com` style address was added to any file |
| no hint about demo shop defects | no "planted bug" style wording in `examples/`, README or docs: the answer key lives outside the repository |
| no localhost link in CI code | nothing in `src/tessella/ci` links to `localhost` or `127.0.0.1`: nobody else can open that from an email |

## When something fails

Fix the cause, never the check. Do not add `noqa`, `nosec` or `gate: ok` to silence a finding
unless the reason is true and written next to it. Re-run until it is green.

## After it is green

1. Run the `pr-quality` skill's judged half (the 12-point scale) if it has not been done on
   this change.
2. Write the commit message in the repository's style: a short title that says what changed
   for the product, then a body that says why. End it with the attribution line the session
   gives.
3. Tell the user the exact push command. Do not run it.
