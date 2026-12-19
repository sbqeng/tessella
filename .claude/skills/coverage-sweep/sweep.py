"""Find the code the tests never run. Runs the whole test suite with line and branch coverage,
then prints (a) the modules below a coverage threshold, and (b) for the files a change
touched, the exact lines and branches no test reaches.

    venv/bin/python .claude/skills/coverage-sweep/sweep.py [--threshold 80] [--base origin/master]

Code that no test reaches is either missing a test or can never run. The report only lists it;
writing the test, or deleting the dead code, is the next step."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = "src/tessella"


def run_coverage(report: Path) -> None:
    """Run pytest under coverage (with branches) and write the JSON report."""
    python = sys.executable
    subprocess.run([python, "-m", "coverage", "run", "--branch", f"--source={SOURCE}", "-m", "pytest", "-q"],
                   check=False, capture_output=True)
    subprocess.run([python, "-m", "coverage", "json", "-o", str(report)], check=True, capture_output=True)


def touched_files(base: str) -> list[str]:
    """Source files added or changed since `base`."""
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AMR", "--merge-base", base, "--", SOURCE],
                         capture_output=True, text=True, check=True).stdout
    return [name for name in out.splitlines() if name.endswith(".py")]


def low_modules(files: dict, threshold: float) -> list[str]:
    """Modules below the threshold, lowest first, as `percent  statements-missed  path`."""
    rows = [(info["summary"]["percent_covered"], info["summary"]["missing_lines"], path)
            for path, info in files.items() if info["summary"]["num_statements"]]
    return [f"{percent:5.1f}%  {missed:4} lines  {path}" for percent, missed, path in sorted(rows)
            if percent < threshold]


def gaps_in(path: str, info: dict) -> list[str]:
    """The lines and branches of one file that no test reaches."""
    out = [f"{path}: lines never run: {', '.join(map(str, info['missing_lines']))}"] if info["missing_lines"] else []
    branches = info.get("missing_branches", [])
    if branches:
        out.append(f"{path}: branches never taken: " + ", ".join(f"{a}->{b}" for a, b in branches))
    return out


def main() -> int:
    """Run coverage and print the report. Always returns 0: it informs, it does not fail."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--threshold", type=float, default=80.0)
    parser.add_argument("--base", default="origin/master")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "coverage.json"
        run_coverage(report)
        data = json.loads(report.read_text())
    files = data["files"]
    print(f"Total coverage: {data['totals']['percent_covered']:.1f}%\n\nModules below {args.threshold:.0f}%:")
    print(*low_modules(files, args.threshold), sep="\n")
    print("\nIn the files this change touches:")
    print(*[line for path in touched_files(args.base) if path in files for line in gaps_in(path, files[path])], sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
