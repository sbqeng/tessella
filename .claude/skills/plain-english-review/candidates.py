"""List the names and docstrings that probably are not plain English, so a person can judge them.
It cannot decide whether a docstring is clear; it finds the usual suspects: abbreviations,
one-letter names, generic names, docstrings of three words or fewer, and docstrings that only
repeat the name.

    venv/bin/python .claude/skills/plain-english-review/candidates.py [files...]

Without files it checks the Python files changed since origin/master. It always exits 0: the
list is a starting point for reading, not a verdict."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

ALLOWED_SHORT = {"i", "n", "x", "y", "_", "a", "b"}  # loop counters, coordinates and test pairs
ABBREVIATIONS = {"ms", "cfg", "tmp", "rec", "ev", "tv", "resp", "req", "msg", "ctx", "idx", "val",
                 "obj", "fn", "func", "cb", "btn", "evt", "res", "ret", "proc", "impl", "mgr", "args", "kw"}
GENERIC = {"data", "handle", "process", "helper", "stuff", "thing", "info", "do", "tmp", "foo", "bar"}
MINIMUM_DOCSTRING_WORDS = 4


def changed_files() -> list[str]:
    """Python files changed since origin/master."""
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AMR", "--merge-base", "origin/master",
                          "--", "*.py"], capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def name_problems(name: str) -> list[str]:
    """What is unclear about one identifier: too short, an abbreviation or a generic word."""
    words = [word for word in name.strip("_").split("_") if word]
    problems = []
    if len(name.strip("_")) <= 2 and name not in ALLOWED_SHORT and not name.startswith("__"):
        problems.append("too short to say what it is")
    problems += [f"'{word}' is an abbreviation" for word in words if word in ABBREVIATIONS]
    problems += [f"'{word}' says nothing about what it is" for word in words if word in GENERIC]
    return problems


def docstring_problems(node: ast.AST, name: str) -> list[str]:
    """What is unclear about a docstring: missing, very short, or only the name again."""
    doc = ast.get_docstring(node)
    if not doc:
        return ["has no docstring"]
    first = re.sub(r"\W+", " ", doc.splitlines()[0]).strip().lower()
    problems = []
    if len(doc.split()) < MINIMUM_DOCSTRING_WORDS:
        problems.append(f"docstring is only {len(doc.split())} words")
    if first == name.replace("_", " ").strip().lower():
        problems.append("docstring only repeats the name")
    return problems


def file_candidates(path: str) -> list[str]:
    """Every suspicious name or docstring in one file, as `file:line  name  why`."""
    tree = ast.parse(Path(path).read_text())
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            reasons = name_problems(node.name) + docstring_problems(node, node.name)
            args = node.args.args if not isinstance(node, ast.ClassDef) else []
            reasons += [f"parameter `{arg.arg}`: {why}" for arg in args if arg.arg not in {"self", "cls"}
                        for why in name_problems(arg.arg)]
            out += [f"{path}:{node.lineno}  {node.name}  {reason}" for reason in reasons]
    return out


def main() -> int:
    """Print the candidates for the given or changed files."""
    files = [name for name in (sys.argv[1:] or changed_files()) if Path(name).is_file()]
    found = [line for path in files for line in file_candidates(path)]
    print(f"{len(files)} files read, {len(found)} candidates to judge.")
    print(*[f"  {line}" for line in found], sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
