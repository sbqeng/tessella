"""Reader interface and dispatch. A new framework = one new reader module."""

from __future__ import annotations

import glob
from pathlib import Path
from typing import Protocol

from tessella.models import Case, Flow


class ReportReader(Protocol):
    """What every test-report reader offers. A new framework is one new module with a READER."""

    name: str

    def can_read(self, path: Path) -> bool:
        """Is this path a report this reader understands?"""

    def read(self, path: Path, redact_keys: list[str]) -> list[Case]:
        """The failures in the report as Cases, with the values of `redact_keys` masked."""


class FlowReader(Protocol):
    """What every recording reader (traces, HAR) offers."""

    name: str

    def can_read(self, path: Path) -> bool:
        """Is this path a recording this reader understands?"""

    def read(self, path: Path, redact_keys: list[str]) -> list[Flow]:
        """The recorded requests as Flows, with the values of `redact_keys` masked."""


def _report_readers() -> list[ReportReader]:
    """Every report reader, most specific first: the first that claims a path reads it."""
    from tessella.collect import allure, findings, junit, playwright_html, pytest_html

    # Order matters: the most specific reader that claims a path wins (a Schemathesis
    # report is JUnit XML too).
    return [playwright_html.READER, allure.READER, pytest_html.READER, findings.SCHEMATHESIS,
            findings.ZAP, junit.READER]


def _flow_readers() -> list[FlowReader]:
    """Every recording reader."""
    from tessella.collect import har, traces

    return [traces.READER, har.READER]


def expand(patterns: list[str]) -> list[Path]:
    """The files and folders matching the glob patterns, each once, sorted. A pattern that is an
    existing path matches itself."""
    paths: list[Path] = []
    for pat in patterns:
        matches = glob.glob(pat, recursive=True) or ([pat] if Path(pat).exists() else [])
        paths.extend(Path(m) for m in matches)
    return sorted(set(paths))


def collect_cases(patterns: list[str], redact_keys: list[str]) -> list[Case]:
    """Every failure in the reports the patterns match, read by the first reader that claims each
    path."""
    cases: list[Case] = []
    for path in expand(patterns):
        for reader in _report_readers():
            if reader.can_read(path):
                cases.extend(reader.read(path, redact_keys))
                break
    return cases


def collect_flows(patterns: list[str], redact_keys: list[str]) -> list[Flow]:
    """Every recorded flow in the traces and HAR files the patterns match."""
    flows: list[Flow] = []
    for path in expand(patterns):
        for reader in _flow_readers():
            if reader.can_read(path):
                flows.extend(reader.read(path, redact_keys))
                break
    return flows
