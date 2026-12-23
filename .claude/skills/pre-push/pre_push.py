"""Everything that must be green before a push: the tests, the quality and security checks, and
the repository's own guard rails (no edited tessella.yaml, noreply commit emails, no private
email, no hints about the demo shop's defects, no localhost links in what CI sends).

    venv/bin/python .claude/skills/pre-push/pre_push.py [--base origin/master]

Prints one line per check and exits 1 if any check failed. A check whose tool is not installed
is reported as skipped, never as passed."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

PRIVATE_EMAIL = re.compile(r"[\w.+-]+@(gmail|outlook|hotmail|yahoo|icloud)\.com", re.IGNORECASE)
NOREPLY_ENDINGS = ("@users.noreply.github.com", "noreply@github.com")  # a person's, and GitHub's own web commits
DEFECT_HINTS = re.compile(r"planted|seeded (bug|defect)|intentional(ly)? (bug|defect|broken)|"
                          r"deliberate(ly)? (bug|defect|broken)|known bug|golden failure", re.IGNORECASE)
LOCALHOST_LINK = re.compile(r"https?://(localhost|127\.0\.0\.1)")
SECURITY_GATE = ".claude/skills/security-gate/gate.py"
MEASURE = ".claude/skills/pr-quality/measure.py"
# Pillow's ImageMath divide crash has no fixed release and Tessella never calls ImageMath; keep in step
# with .github/workflows/security.yml and drop it once Pillow is fixed and the lock regenerated.
IGNORED_VULNERABILITY = "CVE-2026-137940"


def git(*args: str) -> str:
    """The output of a git command."""
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def added_lines(base: str, *paths: str) -> list[tuple[str, str]]:
    """(file, text) for every line the change adds since `base`, optionally only under `paths`."""
    diff = git("diff", "--unified=0", "--merge-base", base, "--", *paths)
    current, found = "", []
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
        elif line.startswith("+") and not line.startswith("+++"):
            found.append((current, line[1:]))
    return found


def run_tool(command: list[str]) -> str:
    """'ok', 'FAILED' or 'skipped (not installed)' for one command run from the repository root."""
    if shutil.which(command[0]) is None and not Path(command[0]).exists():
        return "skipped (not installed)"
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    return "ok" if done.returncode == 0 else f"FAILED\n{(done.stdout + done.stderr)[-1500:]}"


def edited_config(base: str) -> list[str]:
    """Any tessella.yaml in the change: it is the user's own file and is never edited."""
    names = git("diff", "--name-only", "--merge-base", base).splitlines()
    return [name for name in names if Path(name).name == "tessella.yaml"]


def personal_commits(base: str) -> list[str]:
    """Commits since `base` whose author or committer email is not a GitHub noreply address."""
    rows = git("log", f"{base}..HEAD", "--format=%h %ae %ce").splitlines()
    return [row for row in rows if not all(email.endswith(NOREPLY_ENDINGS) for email in row.split()[1:])]


def private_emails(base: str) -> list[str]:
    """Added lines that contain a personal mailbox address."""
    return [f"{path}: {text.strip()[:80]}" for path, text in added_lines(base) if PRIVATE_EMAIL.search(text)]


def defect_hints(base: str) -> list[str]:
    """Added lines that hint at the demo shop's defects: the answer key lives outside the repo."""
    return [f"{path}: {text.strip()[:80]}" for path, text in added_lines(base, "examples", "README.md", "docs")
            if DEFECT_HINTS.search(text)]


def localhost_links(base: str) -> list[str]:
    """Added lines in the CI code that link to localhost: nobody else can open that from an email."""
    return [f"{path}: {text.strip()[:80]}" for path, text in added_lines(base, "src/tessella/ci")
            if LOCALHOST_LINK.search(text)]


def tool_results() -> dict[str, str]:
    """The result of every tool the push depends on."""
    python = sys.executable
    return {
        "tests": run_tool([python, "-m", "pytest", "-q", "-x"]),
        "quality (measure.py --all)": run_tool([python, MEASURE, "--all"]),
        "security gate": run_tool([python, SECURITY_GATE]),
        "bandit": run_tool([str(Path(python).with_name("bandit")), "-q", "-c", "pyproject.toml", "-r", "src"]),
        "pip-audit": run_tool([str(Path(python).with_name("pip-audit")), "--disable-pip",
                               "-r", "requirements.lock", "--ignore-vuln", IGNORED_VULNERABILITY]),
    }


def guard_results(base: str) -> dict[str, list[str]]:
    """The problems each guard rail found (empty list: it passed)."""
    return {
        "no tessella.yaml edited": edited_config(base),
        "commits use a noreply email": personal_commits(base),
        "no personal email added": private_emails(base),
        "no hint about demo shop defects": defect_hints(base),
        "no localhost link added to CI code": localhost_links(base),
    }


def main() -> int:
    """Run every check, print the results, and return 1 if anything failed."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/master")
    base = parser.parse_args().base
    failed = False
    for name, result in tool_results().items():
        print(f"{name:40} {result}")
        failed = failed or result.startswith("FAILED")
    for name, problems in guard_results(base).items():
        print(f"{name:40} {'ok' if not problems else 'FAILED'}")
        print(*[f"    {problem}" for problem in problems], sep="\n", end="\n" if problems else "")
        failed = failed or bool(problems)
    print("\nREADY TO PUSH" if not failed else "\nNOT READY: fix the failures above")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
