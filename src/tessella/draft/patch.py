"""Test patches for test bugs (locator, wait, assertion), written by the `fixer` role and
checked before anyone sees them.

"Local reads, cloud writes": a cloud fixer receives only data classes the policy lets leave,
the redacted summary the local reader produced and the failing test file. A local fixer may
see everything, so it also gets the evidence pack (stack, log lines, test source).

A proposed diff is applied to a temporary copy of the repository, never to your files, and
the failing test is re-run there. The patch is kept only when the test passes on every
re-run; the review queue shows it with that result, and a person applies it.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from tessella import llm
from tessella.config import Settings
from tessella.investigate.rerun import run_once
from tessella.llm import DataClass
from tessella.models import Case, Draft, DraftKind
from tessella.safety.fail_open import contained
from tessella.verdict.pack import budget_chars, evidence_pack
from tessella.verdict.prompts import redacted_summary

SYSTEM = """You fix automated tests. You get a summary of a test failure that was already
diagnosed as a test bug, and the test file. Reply with ONLY a unified diff of the test file
that fixes the test. Do not change product code. If you cannot fix it safely, reply NO_FIX."""

_PY_FILE = re.compile(r"^([\w./\\-]+\.(?:py|ts|js|java))(?:::|$)")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
# Left out of the temporary copy: history, caches, outputs, environments.
SKIP = (".git", ".tessella", "node_modules", "venv", ".venv", "__pycache__", ".pytest_cache",
        "test-results", "playwright-report", "reports", ".mypy_cache", ".ruff_cache", "dist",
        "build")
MAX_COPY_BYTES = 300 * 2**20


def test_file_of(case: Case, repo: str) -> Path | None:
    """Best effort: the file part of a pytest/Playwright test id."""
    head = (case.test_id or case.title).split("::")[0].split(" > ")[0].strip()
    head = re.sub(r":\d+$", "", head)
    if not _PY_FILE.match(head):
        head = head.replace(".", "/") + ".py"  # JUnit classname tests.test_x -> tests/test_x.py
    path = Path(repo) / head
    return path if path.is_file() else None


def propose(case: Case, settings: Settings, approver=None) -> Draft | None:
    """A patch to the failing test from the fixer role, as a draft, or None when there is no
    fixer or no test file."""
    fixer = settings.models.fixer
    if fixer is None:
        return None
    test_file = test_file_of(case, settings.inputs.repo)
    if test_file is None:
        return None
    classes = [DataClass.redacted_summary, DataClass.failing_test_file]
    user = (f"{redacted_summary(case)}\n\nTest file {test_file.name}:\n"
            f"```\n{test_file.read_text()[:12000]}\n```")
    if not fixer.is_cloud:
        user = f"{evidence_pack(case, budget_chars(fixer) // 2)}\n\n{user}"
        classes.append(DataClass.evidence_excerpts)
    reply, _ = llm.complete("fixer", settings, llm.Prompt(SYSTEM, user, classes, approver=approver))
    if "NO_FIX" in reply or "@@" not in reply:
        return None
    return Draft(kind=DraftKind.test_patch, title=f"Fix test: {case.title}",
                 body=clean_diff(reply))


def clean_diff(reply: str) -> str:
    """The diff without the code fences or prose a model sometimes wraps it in."""
    lines = reply.strip().splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith(("--- ", "@@"))), 0)
    body = [ln for ln in lines[start:] if not ln.startswith("```")]
    return "\n".join(body).strip() + "\n"


def _add_line(hunk: tuple[int, list[str], list[str]], line: str) -> None:
    """Add one diff line to a hunk: context to both sides, `-` to the old, `+` to the new."""
    tag, text = (line[:1], line[1:]) if line else (" ", "")
    if tag in (" ", "-"):
        hunk[1].append(text)
    if tag in (" ", "+"):
        hunk[2].append(text)


def _hunks(diff: str) -> list[tuple[int, list[str], list[str]]]:
    """The hunks of a single-file unified diff, each as (its stated start line, old lines,
    new lines)."""
    hunks: list[tuple[int, list[str], list[str]]] = []
    for line in diff.splitlines():
        header = _HUNK.match(line)
        if header:
            hunks.append((int(header.group(1)), [], []))
        elif hunks and not line.startswith(("--- ", "+++ ")):
            _add_line(hunks[-1], line)
    return hunks


def apply_diff(original: str, diff: str) -> str | None:
    """Apply a single-file unified diff. Each hunk's old lines must appear in the file
    (anywhere, nearest to the stated line first); returns None when one does not."""
    out_lines = original.splitlines()
    hunks = _hunks(diff)
    if not hunks:
        return None
    shift = 0
    for start, old, new in hunks:
        want = start - 1 + shift
        spots = [i for i in range(len(out_lines) - len(old) + 1)
                 if out_lines[i:i + len(old)] == old] if old else [max(0, want)]
        if not spots:
            return None
        at = min(spots, key=lambda i: abs(i - want))
        out_lines[at:at + len(old)] = new
        shift += len(new) - len(old)
    return "\n".join(out_lines) + ("\n" if original.endswith("\n") else "")


def repository_size(root: Path) -> int:
    """The size of the repository in bytes, without the folders never copied, counting only until
    it passes MAX_COPY_BYTES."""
    total = 0
    for path in root.rglob("*"):
        if path.is_file() and not any(part in SKIP for part in path.relative_to(root).parts):
            total += path.stat().st_size
        if total > MAX_COPY_BYTES:
            break
    return total


def verify(case: Case, settings: Settings, diff: str) -> tuple[bool | None, str]:
    """(True, why) when the test passes on every re-run in a patched temporary copy,
    (False, why) when it does not, (None, why) when it could not be checked."""
    repo = Path(settings.inputs.repo).resolve()
    test_file = test_file_of(case, str(repo))
    if test_file is None:
        return None, "the test file was not found"
    patched = apply_diff(test_file.read_text(), diff)
    if patched is None:
        return False, "the diff does not apply to the current test file"
    if repository_size(repo) > MAX_COPY_BYTES:
        return None, "the repository is too large to copy for a check"
    attempts = max(1, settings.rerun.attempts)
    with tempfile.TemporaryDirectory(prefix="tessella-fix-") as tmp:
        copy = Path(tmp) / "repo"
        shutil.copytree(repo, copy, ignore=shutil.ignore_patterns(*SKIP), symlinks=True)
        (copy / test_file.resolve().relative_to(repo)).write_text(patched)
        results = [run_once(case, settings.rerun.command, cwd=copy, repo=copy)
                   for _ in range(attempts)]
    if any(passed is None for passed, _ in results):
        return None, "could not run the test: " + next(o for p, o in results if p is None)[:200]
    passed = sum(1 for p, _ in results if p)
    if passed == attempts:
        return True, f"verified: the test passed {passed} of {attempts} re-run(s) with this patch"
    return False, f"the test still failed with this patch ({passed} of {attempts} passed)"


def fix(case: Case, settings: Settings, rerun: bool = True, approver=None) -> tuple[str, str]:
    """(patch, status) for a test bug: a checked patch, or an empty patch with the reason.
    Never raises: a fixer that is down or wrong costs only the patch."""
    draft = contained(lambda: propose(case, settings, approver), lambda error: error)
    if isinstance(draft, Exception):
        return "", f"no patch: the fixer call failed ({type(draft).__name__})"
    if draft is None:
        return "", "no patch: the fixer did not propose one"
    if not rerun:
        return draft.body, "not verified: re-runs are off (--no-rerun)"
    ok, why = contained(lambda: verify(case, settings, draft.body),
                        lambda error: (None, f"{type(error).__name__}: {str(error)[:120]}"))
    if ok is False:
        return "", f"a patch was proposed and rejected: {why}"
    return draft.body, why if ok else f"not verified: {why}"
