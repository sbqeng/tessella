---
name: plain-english-review
description: Judge whether the names and docstrings of the files a change touches are plain English a newcomer understands. Use before every commit and whenever code "is hard to read", "names are unclear" or docstrings are missing, repeat the name, or use jargon. Complements pr-quality, whose script only checks that a docstring exists.
---

# Plain English review

A script can see that a docstring exists. Only a reader can tell whether it helps. This skill is
that reader. The rule (CLAUDE.md): every module, class and function, private ones and tests
included, has a docstring a person new to the code understands without reading the body, and
names are plain words.

## 1. Get the suspects

```bash
venv/bin/python .claude/skills/plain-english-review/candidates.py              # files changed since origin/master
venv/bin/python .claude/skills/plain-english-review/candidates.py path/to/file.py
```

It lists abbreviations (`ms`, `cfg`, `ev`), one-letter names, generic words (`data`,
`handle`, `process`), docstrings of three words or fewer, and docstrings that only repeat the
name. It is a starting point: also read every name and docstring of each touched file, because
the script cannot see a name that is wrong but spelled out.

## 2. Judge each name

- Does it say **what the thing is or does**, not how (`_raw`) or that it exists (`data`)?
- Would a new person guess the type and meaning? `model`, not `ms`; `record_for_eval`, not `_record`.
- Is the same idea called the same thing everywhere? (`case`, never `item` here and `row` there.)

## 3. Judge each docstring

A good docstring says **what it is for**, **what it returns**, and **why** when that is not
obvious. For a test: what behaviour it proves. Bad ones:

- repeat the name ("Handle the request.");
- describe the code line by line instead of the purpose;
- use words only the author knows (internal nicknames, a ticket number);
- are missing on a private helper, a test, or a class.

## 4. Fix and report

Rewrite what fails, in plain sentences (short, no jargon, no "simply"). Keep the style of the
existing docstrings. Report as a list `file:line  name  what was unclear  the new wording`, or
"all clear" with the number of names and docstrings you read. Never lower the bar: do not
rename to a longer vague name or paste the function name into the docstring.
