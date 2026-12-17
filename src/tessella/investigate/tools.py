"""The investigator's tool menu: what the reader may ask for when its first answer is unsure.

A small model does badly when it may do anything, and well when it picks one item from a
short list. So the menu is fixed, each tool is plain code with no model inside (except the
screenshot close-up, which asks the vision role), and every result is ordinary Evidence
with a number the verdict must cite. Only tools that can work for this failure are offered:
no log tool without logs, no diff outside git, no close-up without a screenshot.
"""

from __future__ import annotations

import threading

from tessella.config import Settings
from tessella.investigate import git_diff, test_source
from tessella.investigate.logs import log_evidence
from tessella.investigate.rerun import run_once, test_id_for
from tessella.investigate.vision import describe_region
from tessella.memory.store import Store
from tessella.models import Case, Evidence, EvidenceKind
from tessella.safety.redact import redact_text

# Re-runs share the test environment: never two at once, even when clusters are judged
# in parallel.
_RERUN_LOCK = threading.Lock()

DESCRIPTIONS = {
    "log_window": "backend log lines over a wider time window that contain the text in "
                  "`argument` (an endpoint, an id, an error word)",
    "git_diff": "what changed since the last green run in the file named in `argument` "
                "(a path relative to the repository)",
    "test_source": "more of the failing test's source: 60 lines around the line number in "
                   "`argument`, or around the failing line if `argument` is empty",
    "screenshot_region": "a close-up of the failure screenshot: `argument` is top, bottom, "
                         "left, right, center or x,y,w,h as fractions",
    "rerun_detail": "run the test once more with detailed output (`argument` is ignored)",
}


def _green(settings: Settings) -> str | None:
    """The commit to diff against: inputs.green_ref, or the last triage that saw no failures."""
    if settings.inputs.green_ref:
        return settings.inputs.green_ref
    return Store(settings.storage.path).last_green_commit()


def available(case: Case, settings: Settings, rerun: bool = True) -> dict[str, str]:
    """The tools that can work for this case, with what each one returns. `rerun` False
    (triage --no-rerun) keeps the re-run tool off the menu."""
    repo = settings.inputs.repo
    out = {}
    if settings.logs.path or settings.logs.url:
        out["log_window"] = DESCRIPTIONS["log_window"]
    if _green(settings) and git_diff.is_repo(repo):
        out["git_diff"] = DESCRIPTIONS["git_diff"]
    if test_source.test_source_evidence(case, repo) is not None:
        out["test_source"] = DESCRIPTIONS["test_source"]
    if case.screenshots and settings.models.vision is not None:
        out["screenshot_region"] = DESCRIPTIONS["screenshot_region"]
    if rerun and settings.rerun.command and test_id_for(case, repo):
        out["rerun_detail"] = DESCRIPTIONS["rerun_detail"]
    return out


def _log_window(case: Case, settings: Settings, argument: str) -> Evidence | None:
    """Backend log lines over twice the test's time window that contain `argument`."""
    return log_evidence(case, settings, needle=argument or None, widen=2.0)


def _git_diff(case: Case, settings: Settings, argument: str) -> Evidence | None:
    """What changed since the last green run, in the file `argument` names (or everywhere)."""
    return git_diff.for_case(case, settings.inputs.repo, _green(settings), file=argument or None)


def _test_source(case: Case, settings: Settings, argument: str) -> Evidence | None:
    """More of the failing test's source: around line `argument`, else around the failing line."""
    repo = settings.inputs.repo
    found = test_source.test_source_evidence(case, repo, context=60, redact_keys=settings.redact)
    if found and argument.isdigit():
        return test_source.around(case, repo, int(argument), 30, settings.redact) or found
    return found


def _screenshot_region(case: Case, settings: Settings, argument: str) -> Evidence | None:
    """The vision model's reading of one region of the failure screenshot."""
    return describe_region(case, settings, argument or "center")


def _rerun_detail(case: Case, settings: Settings, argument: str) -> Evidence:  # noqa: ARG001 - every tool takes the model's argument
    """The test run once more with the detailed-output arguments, and what it printed."""
    with _RERUN_LOCK:
        passed, output = run_once(case, f"{settings.rerun.command} {settings.rerun.detail_args}",
                                  repo=settings.inputs.repo)
    state = {True: "passed", False: "failed", None: "could not run"}[passed]
    return Evidence(kind=EvidenceKind.rerun, summary=f"Re-run with detailed output: {state}",
                    excerpt=redact_text(output, settings.redact), ref=settings.rerun.detail_args)


# Each tool on the menu, by the name the model picks it with.
TOOLS = {"log_window": _log_window, "git_diff": _git_diff, "test_source": _test_source,
         "screenshot_region": _screenshot_region, "rerun_detail": _rerun_detail}


def run(tool: str, argument: str, case: Case, settings: Settings) -> Evidence | None:
    """Run the tool the model picked. None when it found nothing (or no such tool); the
    caller tells the model so."""
    chosen = TOOLS.get(tool)
    return chosen(case, settings, (argument or "").strip()) if chosen else None
