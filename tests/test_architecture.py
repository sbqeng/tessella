"""The shape of the code: packages of Tessella never depend on each other in a circle."""

from __future__ import annotations

import ast
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import tessella

ROOT = Path(tessella.__file__).parent


def _imported_packages(source: str) -> set[str]:
    """Top-level parts of Tessella a module imports, wherever the import stands."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        top, *rest = node.module.split(".")
        if top == "tessella":
            found |= {rest[0]} if rest else {alias.name for alias in node.names}
    return found


def _dependencies() -> dict[str, set[str]]:
    """Each package of Tessella and the other packages it imports."""
    graph: dict[str, set[str]] = {}
    for path in ROOT.rglob("*.py"):
        package = path.relative_to(ROOT).with_suffix("").parts[0]
        graph.setdefault(package, set()).update(_imported_packages(path.read_text()) - {package})
    return graph


def test_no_package_depends_on_itself_through_others():
    """No package imports itself through other packages: the package dependencies form no loop."""
    try:
        TopologicalSorter(_dependencies()).prepare()
    except CycleError as exc:
        raise AssertionError("dependency loop: " + " -> ".join(exc.args[1])) from None
