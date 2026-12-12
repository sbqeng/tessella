"""Deterministic evidence for one failure: re-runs, the screenshot diff, the test's source,
logs and the code diff. No model is asked here, except the vision role's screenshot reading."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from tessella.config import Settings
from tessella.investigate import git_diff, preflight
from tessella.investigate.logs import log_evidence
from tessella.investigate.rerun import rerun as rerun_test
from tessella.investigate.test_source import test_source_evidence
from tessella.investigate.vision import describe
from tessella.investigate.visual import visual_evidence
from tessella.models import Case, Evidence, Origin
from tessella.safety.fail_open import quietly

log = logging.getLogger(__name__)


def keep_screenshots(case: Case, settings: Settings) -> None:
    """Copy a case's images next to the store and point the case at the copies. Reports are
    rebuilt on every run (Allure's --clean deletes the old attachments), so a path into a
    report goes stale, and with it the screenshots of a ticket not yet filed."""
    folder = Path(settings.storage.path).parent / "screenshots" / case.id

    def kept(path: str | None) -> str | None:
        """The path of the copy next to the store, or the original path if it cannot be copied or
        is a copy already."""
        source = Path(path) if path else None
        if source is None or not source.is_file() or folder in source.parents:
            return path
        try:
            folder.mkdir(parents=True, exist_ok=True)
            return str(shutil.copy2(source, folder / source.name))
        except OSError:  # a copy we cannot make costs only the copy
            return path

    case.screenshots = [kept(p) for p in case.screenshots]
    for ev in case.evidence:
        ev.image = kept(ev.image)


def _add(case: Case, ev: Evidence | None) -> None:
    """Add a piece of evidence to the case, if there is one."""
    if ev:
        case.evidence.append(ev)


def _visual_diff(case: Case) -> None:
    """A pixel diff against the last green screenshot. No model needed."""
    if not case.screenshots:
        return
    try:
        _add(case, visual_evidence(case))
    except ImportError:  # Pillow not installed: pip install tessella[vision]
        log.debug("no screenshot diff without the vision extra")


def vision_reading(case: Case, settings: Settings) -> None:
    """What the vision role sees on the failure screenshot, as cited evidence."""
    if not case.screenshots or settings.models.vision is None:
        return
    # A policy refusal (screenshots may not leave the network) or a vision server that is
    # down costs only this evidence: the visual diff and the rest still count.
    _add(case, quietly("reading the screenshot", lambda: describe(case, settings), None))


def _logs(case: Case, settings: Settings) -> None:
    """Add the backend log lines around the failure, when a log source is set up."""
    if not (settings.logs.path or settings.logs.url):
        return
    # A log server that is down costs only this evidence.
    _add(case, quietly("reading the logs",
                       lambda: log_evidence(case, settings.logs, settings.network.allow, settings.redact),
                       None))


def gather(lead: Case, settings: Settings, rerun: bool, green: str | None = None,
           problems: list | None = None) -> None:
    """Deterministic evidence, one cluster at a time: re-runs share the test environment,
    so they never run in parallel. `green` is the commit to diff against; `problems` the
    environment problems found before the run, which every cluster carries."""
    if problems:
        lead.evidence.extend(e.model_copy() for e in problems)
    if lead.origin == Origin.probe_finding:
        return  # imported from Schemathesis/ZAP: nothing to re-run, no test source or stack
    if rerun:
        lead.evidence.append(rerun_test(lead, settings.rerun.command, settings.rerun.attempts,
                                        repo=settings.inputs.repo))
    _visual_diff(lead)
    _add(lead, test_source_evidence(lead, settings.inputs.repo, redact_keys=settings.redact))
    _logs(lead, settings)
    if green:
        _add(lead, git_diff.for_case(lead, settings.inputs.repo, green))


def environment_problems(settings: Settings) -> list:
    """Problems with the environment, checked once per run before any cluster."""
    if not settings.preflight.urls:
        return []
    return quietly("the environment check",
                   lambda: preflight.check(settings.preflight.urls, settings.network.allow), [])
