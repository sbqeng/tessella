"""Reading reports: the interface every report reader follows, and the choice of reader.

Each test framework's report format has its own reader module; `collect_cases` asks each
reader whether it can read a path and lets the first one that can turn it into Cases. Support
for a new framework is one new reader module added to the list here."""

from __future__ import annotations

import glob
from pathlib import Path
from typing import Protocol

from tessella.collect import allure, findings, har, junit, playwright_html, pytest_html, traces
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
    # Order matters: the most specific reader that claims a path wins (a Schemathesis
    # report is JUnit XML too).
    return [playwright_html.READER, allure.READER, pytest_html.READER, findings.SCHEMATHESIS,
            findings.ZAP, junit.READER]


def _flow_readers() -> list[FlowReader]:
    """Every recording reader."""
    return [traces.READER, har.READER]


def expand(patterns: list[str]) -> list[Path]:
    """The files and folders matching the glob patterns, each once, sorted. A pattern that is an
    existing path matches itself."""
    paths: list[Path] = []
    for pat in patterns:
        matches = glob.glob(pat, recursive=True) or ([pat] if Path(pat).exists() else [])
        paths.extend(Path(m) for m in matches)
    return sorted(set(paths))


def _first_that_reads(readers: list, path: Path):
    """The first reader that claims this path, or None when none does."""
    return next((reader for reader in readers if reader.can_read(path)), None)


def collect_cases(patterns: list[str], redact_keys: list[str]) -> list[Case]:
    """Every failure in the reports the patterns match, read by the first reader that claims each
    path."""
    cases: list[Case] = []
    for path in expand(patterns):
        reader = _first_that_reads(_report_readers(), path)
        if reader:
            cases.extend(reader.read(path, redact_keys))
    return cases


def collect_flows(patterns: list[str], redact_keys: list[str]) -> list[Flow]:
    """Every recorded flow in the traces and HAR files the patterns match."""
    flows: list[Flow] = []
    for path in expand(patterns):
        reader = _first_that_reads(_flow_readers(), path)
        if reader:
            flows.extend(reader.read(path, redact_keys))
    return flows
