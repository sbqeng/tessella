---
name: config-hands-off
description: Never edit any tessella.yaml (root, examples, anywhere). When a change needs a different setting, change the schema and defaults in config.py and the documented template tessella.example.yaml, then tell the owner the exact lines to change in their own file. Use whenever a task, test run or bug involves a setting, a port, a model or a path in tessella.yaml.
---

# Config hands off

`tessella.yaml` is the owner's own file. It may hold references to real credentials, ports they
chose, and models they pulled. Editing it has twice gone wrong (a rewritten port, a changed
option). The owner's rule: **never touch it, in any folder, for any reason**, not even to make a
test run work.

## What to do instead

| You need | Do |
|---|---|
| a new setting | add it to the schema in `config.py` (strict: unknown keys are rejected) with a safe default, and document it in `tessella.example.yaml` |
| a different default | change it in `config.py` and the example file |
| the owner's file changed | say **which file, which key, which value, and why**, as a short list they can copy |
| a run that needs different settings | pass a different config with `-c <file>` made in a scratch folder (copy the example), never the real one |
| secrets | the config holds only the **name** of an environment variable (`jira.token_env`); never ask for, print or write a value |

## Checks

- `git status` and `git diff --name-only` must never list a file named `tessella.yaml`
  (`pre-push` fails the push if one is in the change).
- Examples under `examples/**/tessella.yaml` count: do not edit them either. They may be
  gitignored or the owner's.
- A new setting also needs: a docstring in `config.py` saying what it does, a test, and a line
  in the README if a user must know.
