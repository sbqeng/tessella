---
name: eval-check
description: Measure how well the local model judges failures with `tessella eval` against the answer key, compare models, and make sure nothing in the repository gives the answer key away. Use after a change to prompts, the verdict code, evidence packing or the model roles, when switching models, or before a release.
---

# Eval check

`tessella eval` scores the reader model on failures whose right category a person decided (the
golden file). It never writes to the store, never uses memory or few-shot examples, and skips
the reply cache unless `--cache`. A prompt change that lowers the score is a regression.

## Rules

- The **answer key lives outside the repository** (the owner keeps it privately). Never copy it
  in, never write a test or comment that reveals which demo shop test hides which defect. The
  demo suite's docstrings are ordinary descriptions of what a test proves.
- Never edit `tessella.yaml`. Models and options are chosen there by the user; tell them what
  to change.
- Local models first: the default is qwen3.5 through Tessella's own Ollama. Cloud roles are
  optional.

## Run

```bash
cd examples/demo_shop
../../venv/bin/tessella eval --golden <path to the golden file>             # one run
../../venv/bin/tessella eval --golden <golden> --model qwen3.5:4b --runs 3  # compare, repeat
```

Read the table: accuracy per model, the failures it got wrong and what it said. The score is
only meaningful with the same golden file and the same prompts (the table prints a prompt hash).

## After a prompt or verdict change

1. Run eval before and after; keep the numbers.
2. If accuracy drops, find which failures changed: usually the evidence pack (cut text) or a
   reply schema the local server cannot enforce.
3. Add the lesson to a test (a prompt or pack test), not only to the prompt.

## Leak check

```bash
git grep -n -i "planted\|seeded\|golden failure\|intentional bug" -- ':!tessella.example.yaml' | grep -v "^.claude/"
```

Anything printed that points at the demo shop is a leak: remove it.
