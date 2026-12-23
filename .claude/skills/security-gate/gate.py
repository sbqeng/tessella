"""The greppable part of the security gate: patterns in Tessella's own code that are almost
always a vulnerability or a way around its safety rules. Run it from the repository root.

    venv/bin/python .claude/skills/security-gate/gate.py [--all]

Without `--all` only files changed since origin/master are checked. A line that is safe on
purpose carries `# gate: ok - <why>`; nothing else silences a finding. Exits 1 on any finding."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# (pattern, what is wrong, where the pattern is allowed: path prefixes)
RULES: list[tuple[re.Pattern[str], str, tuple[str, ...]]] = [
    (re.compile(r"shell\s*=\s*True"), "A02/A05 a shell runs this command: build an argument list instead", ()),
    (re.compile(r"\bos\.system\(|(?<![.\w])eval\(|(?<![.\w])exec\(|__import__\("), "A05 runs text as code",
     (".claude/skills/pr-quality/",)),
    (re.compile(r"\bpickle\.loads?\(|\byaml\.load\(|\bmarshal\.loads?\("), "A08 loads data that can run code", ()),
    (re.compile(r"verify\s*=\s*False"), "A04 turns off certificate checks", ()),
    (re.compile(r"^(?!.*usedforsecurity=False).*\bhashlib\.(md5|sha1)\("), "A04 weak hash used without saying it is not for security", ()),
    (re.compile(r"httpx\.(Client|AsyncClient|get|post|put|delete|request)\("), "A01/A02 a request that skips the network allowlist: use safety.net.client",
     ("src/tessella/safety/net.py", "src/tessella/draft/regression.py", "tests/")),  # regression.py is text of a test
    (re.compile(r"\.execute\(\s*f[\"']"), "A05 SQL built from text: use ? placeholders", ()),
    (re.compile(r"(print|log\w*\.\w+|console\.print)\(.*\b(token|password|secret|api_key)\b", re.IGNORECASE),
     "A09 may print a secret", ("tests/",)),
    (re.compile(r"innerHTML|insertAdjacentHTML|document\.write"), "A05 puts text into the page as HTML: use textContent", ()),
    (re.compile(r"host\s*=\s*[\"']0\.0\.0\.0[\"']"), "A02 listens on every network card: needs the HTTPS check", ("tests/",)),
    (re.compile(r"\|\s*safe\b|Markup\("), "A05 turns off HTML escaping", ()),
    (re.compile(r"tarfile\.open\(.*\)\.extractall|\.extractall\((?![^)]*filter=)"), "A01 unpacks an archive that can write outside its folder: pass filter=\"data\"", ()),
]
OK_MARK = "gate: ok"  # on the line itself or the line above, with the reason
SKIPPED = ("venv", ".venv", "node_modules", "examples", ".claude/skills/security-gate",
           "tests/test_skills.py")  # these two hold the patterns on purpose, as text


def changed(base: str) -> list[str]:
    """Python and HTML files added or changed since `base`."""
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AMR", "--merge-base", base],
                         capture_output=True, text=True, check=True).stdout
    return [name for name in out.splitlines() if name.endswith((".py", ".html", ".js"))]


def everything() -> list[str]:
    """Every tracked Python, HTML and JavaScript file."""
    out = subprocess.run(["git", "ls-files", "*.py", "*.html", "*.js"], capture_output=True, text=True,
                         check=True).stdout
    return out.splitlines()


def findings_in(path: str) -> list[str]:
    """The rule violations in one file, as `file:line  reason  the line`."""
    if any(path.startswith(part) for part in SKIPPED) or not Path(path).is_file():
        return []
    found = []
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    for number, line in enumerate(lines, 1):
        if OK_MARK in line or OK_MARK in lines[number - 2] or line.lstrip().startswith("#"):
            continue
        found += [f"{path}:{number}  {reason}  `{line.strip()[:70]}`" for pattern, reason, allowed in RULES
                  if pattern.search(line) and not path.startswith(allowed)]
    return found


def main() -> int:
    """Check the files, print the findings, and return 1 if there are any."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--all", action="store_true", help="check every tracked file")
    parser.add_argument("--base", default="origin/master")
    args = parser.parse_args()
    files = everything() if args.all else changed(args.base)
    found = [line for path in files for line in findings_in(path)]
    print(f"Security gate: {len(files)} files checked, {len(found)} findings.")
    print(*[f"  {line}" for line in found], sep="\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
