"""Measure the quality rules of CLAUDE.md on Python files and print every finding.

By default it checks every Python file a change touched (against origin/master), in full: a
touched file must be clean, not just no worse. `--all` checks the whole repository.
Standard library only, plus ruff (the dev extra).

    python .claude/skills/pr-quality/measure.py [--base origin/master | --all]

Two kinds of check:
- ruff rules, with the limits below (complexity, nesting, statements, arguments, try/except
  shape, imports inside functions, commented-out code, unused arguments);
- shape rules ruff has no rule for, checked here on the syntax tree: a docstring on every
  module, class and function (tests included), no loop inside another loop in one function,
  at most one try per function, no catch-all `except Exception` outside `safety/fail_open.py`,
  and no function longer than MAX_LINES lines.
"""

from __future__ import annotations
import argparse
import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

RUFF_RULES = ("PLC0415,C901,PLR0911,PLR0912,PLR0913,PLR0915,PLR1702,SIM,ARG,ERA001,"
              "TRY300,TRY301,PERF401")
# In tests a stand-in must accept the arguments the real function is called with, and a
# fixture may be requested only for what it sets up, so unused arguments are allowed there.
TEST_EXCEPTIONS = ("ARG",)
RUFF_LIMITS = ["--config", "lint.mccabe.max-complexity=8",
               "--config", "lint.pylint.max-nested-blocks=3",
               "--config", "lint.pylint.max-statements=30"]
MAX_LINES = 40  # a function longer than this is split into named steps
CATCH_ALL_HOME = "src/tessella/safety/fail_open.py"  # the one place allowed to catch everything
LATE_IMPORT_HOME = "src/tessella/extras.py"  # the one place allowed to import while running
# examples/ holds the demo app Tessella is tested against, not Tessella itself.
SKIPPED = (".venv", "venv", "node_modules", ".tessella", "__pycache__", "examples")


def git(*args: str) -> str:
    """The output of a git command, which must succeed."""
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def changed_files(base: str) -> list[str]:
    """Python files added or changed since `base` (HEAD: uncommitted work only)."""
    spec = [base] if base == "HEAD" else ["--merge-base", base]
    out = git("diff", "--name-only", "--diff-filter=AMR", *spec, "--", "*.py")
    return [f for f in out.splitlines() if f and Path(f).exists()]


def all_files() -> list[str]:
    """Every tracked Python file in the repository."""
    return [f for f in git("ls-files", "*.py").splitlines()
            if not any(part in SKIPPED for part in Path(f).parts)]


def ruff_findings(files: list[str]) -> list[str]:
    """Ruff's findings for the rules and limits above, as printable lines."""
    ruff = shutil.which("ruff") or str(Path(sys.executable).with_name("ruff"))
    command = [ruff, "check", "--preview", "--select", RUFF_RULES, *RUFF_LIMITS,
               "--output-format", "json", "--no-cache", *files]
    rows = json.loads(subprocess.run(command, capture_output=True, text=True).stdout or "[]")
    cwd = Path.cwd()
    found = []
    for r in rows:
        path = Path(r["filename"]).relative_to(cwd)
        if path.parts[0] == "tests" and r["code"].startswith(TEST_EXCEPTIONS):
            continue
        found.append(f"{path}:{r['location']['row']}  {r['code']}  {r['message']}")
    return found


def _caught_names(handler: ast.ExceptHandler) -> list[str]:
    """The names of the errors an except clause catches ([] for a bare `except:`)."""
    caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return [getattr(node, "id", "") for node in caught if node is not None]


def _is_catch_all(handler: ast.ExceptHandler) -> bool:
    """Does this except clause catch everything (bare, or naming Exception or BaseException, alone
    or in a tuple) and keep it? A clause that cleans up and raises the error again swallows
    nothing, so it is allowed."""
    names = _caught_names(handler)
    catches_all = not names or "Exception" in names or "BaseException" in names
    reraises = isinstance(handler.body[-1], ast.Raise) and handler.body[-1].exc is None
    return catches_all and not reraises


def _is_silent(handler: ast.ExceptHandler) -> bool:
    """Does this except clause do nothing with the error (a lone `pass`)? Say why it is safe to
    ignore with contextlib.suppress(<the error>), or handle it."""
    return len(handler.body) == 1 and isinstance(handler.body[0], ast.Pass)


def _compared_name(branch: ast.If) -> str | None:
    """What this branch's test compares with fixed values (`kind` in `kind == "a"` or
    `kind in ("a", "b")`), or None when the test is anything else."""
    test = branch.test
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.In))):
        return None
    fixed = test.comparators[0]
    values = fixed.elts if isinstance(fixed, (ast.Tuple, ast.List, ast.Set)) else [fixed]
    if all(isinstance(value, (ast.Constant, ast.Attribute)) for value in values):
        return ast.unparse(test.left)
    return None


def _chain_from(head: ast.If) -> list[ast.If]:
    """The branches of an if/elif chain, starting at its first `if`."""
    branches = [head]
    while len(branches[-1].orelse) == 1 and isinstance(branches[-1].orelse[0], ast.If):
        branches.append(branches[-1].orelse[0])
    return branches


def _lookup_chain_findings(path: str, tree: ast.AST) -> list[str]:
    """If/elif chains of three or more branches that all compare one thing with fixed values: a
    lookup table (a dict of name to function or value) reads better and grows without editing
    the chain."""
    inner = {id(branch) for node in ast.walk(tree) if isinstance(node, ast.If)
             for branch in _chain_from(node)[1:]}
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If) or id(node) in inner:
            continue
        branches = _chain_from(node)
        compared = {_compared_name(branch) for branch in branches}
        if len(branches) >= 3 and len(compared) == 1 and None not in compared:
            out.append(f"{path}:{node.lineno}  CHAIN  {len(branches)} branches compare "
                       f"`{compared.pop()}` with fixed values; use a lookup table")
    return out


def _is_late_import(call: ast.Call) -> bool:
    """Is this call `__import__(...)` or `import_module(...)`: an import statement in disguise,
    which ruff's import-inside-function rule does not see?"""
    name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
    return name in ("__import__", "import_module")


def _loops_inside(node: ast.AST) -> list[ast.AST]:
    """The loops nested anywhere inside `node`'s own body (not inside inner functions)."""
    found = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(child, (ast.For, ast.AsyncFor, ast.While)):
            found.append(child)
        found += _loops_inside(child)
    return found


def _function_findings(path: str, function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Shape findings for one function: length, loops in loops, how many try blocks."""
    out = []
    lines = function.end_lineno - function.lineno + 1
    if lines > MAX_LINES:
        out.append(f"{path}:{function.lineno}  LONG  `{function.name}` is {lines} lines (max {MAX_LINES})")
    out += [f"{path}:{loop.lineno}  LOOP  a loop inside a loop in `{function.name}`; "
            "move the inner loop into a named function"
            for loop in _loops_inside(function) if _loops_inside(loop)]
    tries = [n for n in ast.walk(function) if isinstance(n, ast.Try)]
    if len(tries) > 1:
        out.append(f"{path}:{function.lineno}  TRY  `{function.name}` has {len(tries)} try blocks (max 1)")
    return out


def shape_findings(path: str) -> list[str]:
    """Docstrings, loops in loops, try blocks, catch-alls, silent excepts, if/elif chains that
    should be tables, hidden imports and long functions in one file."""
    tree = ast.parse(Path(path).read_text())
    out = [] if ast.get_docstring(tree) else [f"{path}:1  DOC  module has no docstring"]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            dunder = node.name.startswith("__") and node.name.endswith("__")  # Python's own protocol
            if not ast.get_docstring(node) and not dunder:
                out.append(f"{path}:{node.lineno}  DOC  `{node.name}` has no docstring")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out += _function_findings(path, node)
        if isinstance(node, ast.Call) and _is_late_import(node) and path != LATE_IMPORT_HOME:
            out.append(f"{path}:{node.lineno}  IMPORT  an import inside code; import at the top "
                       "of the module, or load an optional package through tessella.extras")
        if isinstance(node, ast.ExceptHandler) and _is_catch_all(node) and path != CATCH_ALL_HOME:
            out.append(f"{path}:{node.lineno}  CATCH  catch-all except; use safety.fail_open "
                       "or catch the errors that can happen")
        if isinstance(node, ast.ExceptHandler) and _is_silent(node):
            out.append(f"{path}:{node.lineno}  SILENT  except that only passes; use "
                       "contextlib.suppress(<the error>) or handle it")
    return out + _lookup_chain_findings(path, tree)


def main() -> int:
    """Print every finding in the files to check; exit 1 if there is any."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/master")
    parser.add_argument("--all", action="store_true", help="check the whole repository")
    args = parser.parse_args()
    files = all_files() if args.all else changed_files(args.base)
    if not files:
        print("No Python files to check.")
        return 0
    found = ruff_findings(files) + [line for f in files for line in shape_findings(f)]
    print(f"Checked {len(files)} Python files. Findings: {len(found)}.")
    for line in sorted(found):
        print(f"  {line}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
