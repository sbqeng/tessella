"""JUnit XML reader. Most frameworks can emit it (pytest --junitxml, Maven Surefire, .NET, Jest)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import defusedxml.ElementTree as SafeET

from tessella.models import Case, Evidence, EvidenceKind, Origin
from tessella.safety.redact import redact_text


def _local_time(stamp: str | None) -> datetime | None:
    """A report timestamp as naive local time (how logs are read), or None if it cannot be read."""
    try:
        t = datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return None
    return t.astimezone().replace(tzinfo=None) if t and t.tzinfo else t


def _times(root) -> dict[int, tuple[datetime, datetime]]:
    """Test start and end, from each suite's timestamp plus the time of the tests before
    it (suites run their tests in order). Keyed by id() of the testcase element."""
    out: dict[int, tuple[datetime, datetime]] = {}
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    for suite in suites:
        out.update(_suite_times(suite))
    return out


def _duration(testcase) -> timedelta:
    """How long a test took, from its `time` attribute (zero when missing or unreadable)."""
    try:
        return timedelta(seconds=float(testcase.get("time") or 0))
    except ValueError:
        return timedelta(0)


def _suite_times(suite) -> dict[int, tuple[datetime, datetime]]:
    """Each test's start and end in one suite: the suite's timestamp plus the tests before it.
    Empty when the suite has no timestamp."""
    at = _local_time(suite.get("timestamp"))
    if at is None:
        return {}
    out = {}
    for testcase in suite.findall("testcase"):
        took = _duration(testcase)
        out[id(testcase)] = (at, at + took)
        at += took
    return out


class JUnitReader:
    """Reads JUnit XML into Cases, one per failed test."""

    name = "junit"

    def can_read(self, path: Path) -> bool:
        """Is this path JUnit XML?"""
        if path.suffix.lower() != ".xml" or not path.is_file():
            return False
        head = path.read_text(errors="ignore")[:2000]
        return "<testsuite" in head or "<testsuites" in head

    def read(self, path: Path, redact_keys: list[str]) -> list[Case]:
        """One Case per failed or broken test, with the values of `redact_keys` masked."""
        root = SafeET.parse(path).getroot()
        times = _times(root)
        cases: list[Case] = []
        for tc in root.iter("testcase"):
            problem = tc.find("failure")
            if problem is None:
                problem = tc.find("error")
            if problem is None:
                continue
            classname = tc.get("classname", "")
            name = tc.get("name", "")
            title = f"{classname}::{name}" if classname else name
            message = redact_text(problem.get("message", ""), redact_keys)
            stack = redact_text(problem.text or "", redact_keys)
            cases.append(
                Case(
                    id=Case.make_id(str(path), title),
                    origin=Origin.test_failure,
                    title=title,
                    message=message,
                    stack=stack,
                    source=str(path),
                    started_at=times.get(id(tc), (None, None))[0],
                    failed_at=times.get(id(tc), (None, None))[1],
                    evidence=[
                        Evidence(
                            kind=EvidenceKind.report,
                            summary=f"{problem.tag} in JUnit report",
                            excerpt=(message + "\n" + stack).strip()[:4000],
                            ref=str(path),
                        )
                    ],
                )
            )
        return cases


READER = JUnitReader()
