"""Re-run a failing test with the team's own command to separate flaky from real."""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path

from tessella.models import Case, Evidence, EvidenceKind

# pytest exit codes that mean "the command never ran the test": interrupted, internal error,
# usage error (e.g. a node id that doesn't exist), no tests collected.
TIMEOUT_S = 600  # a test run that takes longer counts as a failure

_PYTEST_NOT_RUN = {2, 3, 4, 5}
_NOTHING_RAN = re.compile(
    r"no tests ran|no tests found|not found: |ERROR: file or directory not found", re.IGNORECASE)
_NODE_PATH = re.compile(r"^[\w./\\-]+\.(?:py|ts|js|mjs|cjs|tsx|jsx)(?:::|:\d+|$)")


def test_id_for(case: Case, repo: str | Path = ".") -> str | None:
    """The id to put in {test_id}: the reader's own id, a title that already is a path-based
    id, or a JUnit `dotted.module::name` title mapped to the pytest file found under `repo`.
    None when no runnable id can be derived; the caller then skips the re-run."""
    if case.test_id:
        return case.test_id
    title = case.title.strip()
    if _NODE_PATH.match(title):
        return title
    dotted, sep, name = title.partition("::")
    if not sep or not dotted or "/" in dotted or " " in dotted:
        return None
    parts = dotted.split(".")
    for cut in range(len(parts), 0, -1):  # longest module path that exists; the rest are classes
        module = "/".join(parts[:cut]) + ".py"
        if (Path(repo) / module).is_file():
            return "::".join([module, *parts[cut:], name])
    return None


def command_line(command: str, test_id: str) -> list[str]:
    """The re-run command as arguments, with the test id as exactly one of them. The id comes
    from a report, so a space or a leading dash in it must never add an option of its own."""
    return shlex.split(command.format(test_id=shlex.quote(test_id)))


def _never_ran(cmd: list[str], proc: subprocess.CompletedProcess) -> bool:
    """Did the command fail before running the test (no test matched, a usage error)? Then the
    result says nothing about the test."""
    if proc.returncode == 0:
        return False
    if "pytest" in " ".join(cmd[:3]) and proc.returncode in _PYTEST_NOT_RUN:
        return True
    return bool(_NOTHING_RAN.search((proc.stdout or "") + (proc.stderr or "")))


def _run_test(cmd: list[str], cwd: str | Path | None = None,
              env: dict[str, str] | None = None) -> tuple[bool | None, str]:
    """Run the test command once: (passed, last lines of output). passed is None when it could
    not run the test at all (it did not start, or ran no test); a timeout is a failure."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S, cwd=cwd,
                              check=False, env=env)
    except OSError as exc:
        return None, f"could not start: {exc}"
    except subprocess.TimeoutExpired:
        return False, f"timed out after {TIMEOUT_S} s"
    output = "\n".join(((proc.stdout or "") + (proc.stderr or "")).splitlines()[-80:])
    if _never_ran(cmd, proc):
        return None, f"exit {proc.returncode}, the test did not run\n{output}"
    return proc.returncode == 0, output


def run_once(case: Case, command: str, cwd: str | Path | None = None, repo: str | Path = ".",
             env: dict[str, str] | None = None) -> tuple[bool | None, str]:
    """One run of the test: (passed, last lines of output). passed is None when the command
    could not run the test at all. `command` has {test_id} and any extra arguments."""
    test_id = test_id_for(case, repo)
    if test_id is None:
        return None, "no runnable test id"
    return _run_test(command_line(command, test_id), cwd, env)


def _rerun_summary(results: list[bool]) -> str:
    """What the re-runs show: a consistent failure, all passed (flaky or environment), or flaky."""
    runs, passed = len(results), sum(results)
    if passed == 0:
        return f"Failed on all {runs} re-runs: consistent failure"
    if passed == runs:
        return f"Passed on all {runs} re-runs: likely flaky or environment"
    return f"Passed {passed} of {runs} re-runs: flaky"


def rerun(case: Case, command: str, attempts: int = 2, repo: str | Path = ".") -> Evidence:
    """Run `command` (with {test_id}) `attempts` times; passes on retry = flaky candidate.
    A command that could not run the test (no id, unknown id, missing binary) is reported
    as such, never as a consistent failure."""
    test_id = test_id_for(case, repo)
    if test_id is None:
        return Evidence(kind=EvidenceKind.rerun,
                        summary="Not re-run: the report gives no runnable test id",
                        excerpt=case.title)
    cmd = command_line(command, test_id)
    outcomes = [_run_test(cmd) for _ in range(attempts)]
    results = [passed for passed, _ in outcomes if passed is not None]
    if not results:
        problems = [output.splitlines()[0] for _, output in outcomes]
        return Evidence(kind=EvidenceKind.rerun, summary=f"Could not re-run: {problems[-1]}",
                        excerpt="\n".join(problems), ref=" ".join(cmd))
    return Evidence(kind=EvidenceKind.rerun, summary=_rerun_summary(results), excerpt=str(results),
                    ref=" ".join(cmd))
