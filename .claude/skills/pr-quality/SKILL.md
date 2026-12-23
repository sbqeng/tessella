---
name: pr-quality
description: Score a change or pull request in Tessella against SOLID, DRY, YAGNI, KISS, plain names and docstrings, and the import and structure rules, out of 12, with findings by file and line. Use before every commit, before opening or updating a pull request, and whenever asked to review code quality, readability, maintainability or "spaghetti code".
---

# PR quality: a 12-point scale

This skill grades a change, not the whole codebase. It answers one question: does this diff
leave Tessella easier or harder to read, extend and maintain? The rules it enforces are the
"Code quality" section of CLAUDE.md.

## 1. Find the change

- A pull request or branch: `git diff --merge-base origin/master...HEAD` (fetch `origin master`
  first). Uncommitted work: `git diff HEAD`. A PR number with `gh` available: `gh pr diff <n>`.
- List the changed Python files: `git diff --name-only --diff-filter=AM <base> -- '*.py'`.
- Read every changed hunk with enough context to understand it. Read the whole function or
  class a hunk sits in, not just the changed lines.

## 2. Measure (objective)

Run the measurement script from the repository root. It checks every Python file the change
touched, in full: a touched file must be clean, not only no worse.

```bash
venv/bin/python .claude/skills/pr-quality/measure.py              # files changed since origin/master
venv/bin/python .claude/skills/pr-quality/measure.py --base HEAD  # uncommitted work only
venv/bin/python .claude/skills/pr-quality/measure.py --all        # the whole repository
```

What it reports (the limits are CLAUDE.md's "Code quality" section):

| Code | Finding |
|---|---|
| DOC | a module, class or function (tests included) with no docstring |
| LOOP | a loop inside another loop in one function |
| TRY | more than one try block in a function |
| CATCH | a catch-all `except` (bare, `Exception` or `BaseException`, alone or in a tuple) outside `safety/fail_open.py` |
| SILENT | an `except` whose whole body is `pass`: use `contextlib.suppress(<the error>)`, or handle it |
| CHAIN | an if/elif chain of three or more branches that all compare one thing with fixed values: use a lookup table (a dict of name to function) |
| LONG | a function over 40 lines |
| C901, PLR1702 | complexity over 8, nesting over 3 blocks |
| PLR0911/0912/0913/0915 | too many returns, branches, parameters (5) or statements (30) |
| PLC0415 | an import inside a function (never: optional extras load through `tessella.extras`) |
| TRY300/301, SIM, PERF401 | try/except and loop shapes with a simpler form |
| ARG, ERA001 | unused arguments, commented-out code |

Any finding in a touched file fails the change. Two kinds are never findings: Python's own
protocol methods (`__enter__`, `__exit__`) need no docstring, and in tests a stand-in may keep
arguments it does not use, because it must accept what the real function is called with. A finding that is a documented exception (a
Typer or FastAPI command's one-parameter-per-option signature) carries
a `noqa` with the reason; anything else is fixed, never silenced.

## 3. Judge (the scale)

Score each criterion 0, 1 or 2. Look for the problems listed; every point lost needs a
finding with `file:line`, what is wrong, and the fix.

| Criterion | 2 = good | Look for |
|---|---|---|
| **Single responsibility (S of SOLID)** | Each new or changed function, class and module has one job | A function that parses, decides and prints; a module gaining an unrelated feature; a class with flags that switch its behaviour |
| **Open/closed and dependencies (O, I, D)** | New behaviour plugs into existing seams; collaborators passed in | New `if kind == ...` / `elif` chains that pick an action by name (`measure.py` flags three or more branches as CHAIN; a table also lets a new kind plug in) and anywhere a registry exists (`READER`, `ORACLES`, model roles); reaching into another module's `_private` names; hard-wired globals that tests must patch |
| **DRY** | No logic or literal repeated; existing helpers reused | Copy-pasted blocks with small edits; a new helper that duplicates one already in the codebase (grep for it); the same string, path or number in several places |
| **YAGNI** | Only what the task needs | Parameters, options, config keys or branches nothing uses yet; abstractions with one caller "for later"; dead or commented-out code; leftovers the change made unused |
| **KISS and structure** | Short, flat code; one narrow try; imports at the top | Functions over 40 lines, over 5 parameters, complexity over 8 or nested over 3 deep; a loop inside a loop; more than one try, a try around more than the call that fails, a catch-all instead of the errors that can happen or `safety.fail_open`; clever one-liners; imports inside functions (optional extras load through `tessella.extras`); hidden state |
| **Names and docstrings** | A person new to the code understands every name and every docstring without reading the body | Abbreviations and initials (`ms`, `rec`, `cfg`, `d`, `tv`); vague or generic names (`data`, `tmp`, `do_it`, `_call`, `_send`, `handle`, `process`); a name that says how instead of what (`_raw`, `_Capture`); a module, class or function with no docstring, or one that repeats the name, uses jargon, or doesn't say what it returns or why it exists. Read every name and docstring in each touched file: a docstring must say what the thing is for in words a newcomer understands, never just repeat the name |

**Total out of 12.** Any measured finding in a touched file takes the matching criterion to at
most 1, and the change is not done until `measure.py` reports none.

| Score | Verdict |
|---|---|
| 11 to 12 | Ready: commit or merge |
| 8 to 10 | Fix the findings first, then score again |
| 0 to 7 | Rework: the design needs to change, not just details |

## 4. Report

Reply in this shape, nothing longer than it needs to be:

```text
PR quality: 9/12 (fix first)
  Single responsibility   2
  Open/closed, deps       2
  DRY                     1   src/tessella/foo.py:42 repeats the URL building in bar.py:17; call bar.url()
  YAGNI                   2
  KISS and structure      1   src/tessella/foo.py:88 import inside run(); move to the top
  Names and docstrings    1   src/tessella/foo.py:12 `ms` and `_go()` say nothing; `model`, `_send_to_server()`, and a docstring
Measured: 2 new findings (PLC0415 foo.py:88, D103 foo.py:12)
```

Then, if asked to fix or if this skill runs before your own commit, fix every finding,
re-run `measure.py` and the tests (`venv/bin/pytest`), and score again until it is 11 or 12.
Never lower the bar by editing the rules, adding `noqa` or `nosec` to silence a finding, or
moving code around without simplifying it.
