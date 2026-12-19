---
name: architecture-map
description: Draw the map of Tessella's packages from the real imports and flag dependency loops and imports of another package's private names. Use after a change that adds, moves or splits modules, when asked how the project is structured or how it scales, and when a change adds an import between packages.
---

# Architecture map

The shape of Tessella is a set of packages that depend on each other in one direction (no
loops), each with one job, extended through tables instead of branches. This skill shows that
shape from the code, so it is never out of date, and warns when it breaks.

## Run

```bash
venv/bin/python .claude/skills/architecture-map/map.py                        # a Mermaid diagram on screen
venv/bin/python .claude/skills/architecture-map/map.py --write docs/architecture.md
```

An arrow `a --> b` means "a imports from b". The script exits 1 and says which if it finds:

- **a dependency loop** between packages (`a -> b -> a`). Fix the loop: move the shared piece
  down into the package both can depend on (usually `models`, `config` or `safety`). Never
  fix a loop with an import inside a function.
- **a private name** (`_name`) imported from another package. Make it public (and give it a
  docstring) or add a function that does the job.

`tests/test_architecture.py` guards the loop rule in the test suite too.

## Read the map, then judge

- Do arrows point **down** the layers? Low-level packages (`models`, `config`, `safety`) should
  import little; the pipeline and the command line sit on top.
- Does a package have **many arrows out**? It may do too many jobs; split it.
- Does a new package duplicate one that exists? Look for the existing seam first.
- Local models stay the default: `llm` calls local roles through `net.client`, and cloud roles
  (LiteLLM) are optional and behind `extras`.
- Where does this scale? New formats, boards, log sources and checks must be one new module and
  one table entry (`new-integration`), not edits across packages.

## Report

The diagram (paste into the answer), the problems found and their fix, and any package you
think should be split, with the reason.
