"""List what is marked as planned in Tessella, and find unbuilt code that is not marked.

    venv/bin/python .claude/skills/planned-markers/planned.py

Planned features are kept, never deleted, and marked with PLANNED in a docstring or a
TODO(<area>) comment. This lists every marker (the project's roadmap in code) and finds
functions that look like unbuilt stubs but carry no marker. Exits 1 if there are unmarked stubs."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

MARKER = re.compile(r"PLANNED|TODO\(")
SAYS_PLANNED = re.compile(r"\bplanned\b|TODO\(", re.IGNORECASE)  # any wording that marks it as planned
STUB_TEXT = re.compile(r"not built|not implemented|coming soon", re.IGNORECASE)


def tracked_python() -> list[str]:
    """Every tracked Python file under src/ (the product, not the tests or demo)."""
    out = subprocess.run(["git", "ls-files", "src/*.py"], capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def markers_in(path: str) -> list[str]:
    """Every PLANNED or TODO( line in a file, as `file:line  text`."""
    lines = Path(path).read_text().splitlines()
    return [f"{path}:{number}  {line.strip()[:100]}" for number, line in enumerate(lines, 1) if MARKER.search(line)]


def raises_not_implemented(node: ast.AST) -> bool:
    """Does this function body raise NotImplementedError?"""
    return any(isinstance(child, ast.Raise) and "NotImplementedError" in ast.unparse(child) for child in ast.walk(node))


def unmarked_stubs(path: str) -> list[str]:
    """Functions that say they are unbuilt (in the docstring or by raising NotImplementedError)
    without a PLANNED or TODO( marker in their own text or in the module's docstring."""
    tree = ast.parse(Path(path).read_text())
    if SAYS_PLANNED.search(ast.get_docstring(tree) or ""):
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        text = ast.get_docstring(node) or ""
        source = ast.get_source_segment(Path(path).read_text(), node) or ""
        stubby = raises_not_implemented(node) or STUB_TEXT.search(text)
        if stubby and not SAYS_PLANNED.search(source):
            found.append(f"{path}:{node.lineno}  {node.name} looks unbuilt but is not marked PLANNED")
    return found


def main() -> int:
    """Print the roadmap and the unmarked stubs; return 1 if there are unmarked stubs."""
    files = tracked_python()
    markers = [line for path in files for line in markers_in(path)]
    stubs = [line for path in files for line in unmarked_stubs(path)]
    print(f"{len(markers)} planned markers:")
    print(*[f"  {line}" for line in markers], sep="\n")
    print(f"\n{len(stubs)} unmarked stubs:")
    print(*[f"  {line}" for line in stubs], sep="\n")
    return 1 if stubs else 0


if __name__ == "__main__":
    sys.exit(main())
