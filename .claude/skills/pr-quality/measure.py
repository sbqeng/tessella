"""Ruff's quality rules on the files a change touched, at the base and at the head: prints
only the findings the change added. Standard library only; needs ruff (the dev extra).

    python .claude/skills/pr-quality/measure.py [--base origin/master]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

# D100-D104, D106: a public module, class, method or function with no docstring.
RULES = "PLC0415,C901,PLR0911,PLR0912,PLR0913,PLR0915,SIM,ARG,ERA001,D100,D101,D102,D103,D104,D106"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def changed_files(base: str) -> list[str]:
    spec = [base] if base == "HEAD" else ["--merge-base", base]
    out = git("diff", "--name-only", "--diff-filter=AM", *spec, "--", "*.py")
    return [f for f in out.splitlines() if f]


def findings(ruff: str, files: dict[str, str]) -> Counter:
    """Findings per (file, rule, message), counted, for files given as {path: source}."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, source in files.items():
            target = Path(tmp, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source)
        result = subprocess.run([ruff, "check", "--select", RULES, "--output-format", "json",
                                 "--no-cache", "."], cwd=tmp, capture_output=True, text=True)
        rows = json.loads(result.stdout or "[]")
    # sizes in a message ("Too many statements (203 > 50)") change with any edit: not a new finding
    found = Counter((str(Path(r["filename"]).relative_to(Path(tmp).resolve())), r["code"],
                     re.sub(r"\s*\(\d+ > \d+\)", "", r["message"])) for r in rows)
    # A test's name already says what it checks: docstrings are required in src/ only.
    return Counter({k: n for k, n in found.items() if not (k[1].startswith("D") and k[0].startswith("tests/"))})


def source_at(rev: str, path: str) -> str | None:
    shown = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True, text=True)
    return shown.stdout if shown.returncode == 0 else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/master")
    args = parser.parse_args()
    ruff = shutil.which("ruff") or str(Path(sys.executable).with_name("ruff"))
    files = changed_files(args.base)
    if not files:
        print("No changed Python files.")
        return 0
    base_rev = "HEAD" if args.base == "HEAD" else git("merge-base", args.base, "HEAD").strip()
    before = findings(ruff, {f: s for f in files if (s := source_at(base_rev, f)) is not None})
    after = findings(ruff, {f: Path(f).read_text() for f in files if Path(f).exists()})
    added = after - before
    print(f"Changed Python files: {len(files)}. New quality findings: {sum(added.values())}.")
    for (path, code, message), count in sorted(added.items()):
        print(f"  {code}  {path}  {message}" + (f"  (x{count})" if count > 1 else ""))
    return 1 if added else 0


if __name__ == "__main__":
    sys.exit(main())
