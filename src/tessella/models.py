"""The Case model: one set of data structures shared by every stage.

Readers turn every input (HTML reports, JUnit, traces, HAR) into Cases and Flows.
No later stage touches raw files. Evidence is stored before any model runs,
so every verdict can be checked.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Origin(StrEnum):
    """Where a failure came from: a test report, or a finding imported from a probe tool."""

    test_failure = "test_failure"  # from a report (triage)
    probe_finding = "probe_finding"  # from replaying a flow (probe)


class Category(StrEnum):
    """What kind of failure it is. product_bug and test_bug get a ticket draft, flaky too; the rest
    wait for a person's call."""

    product_bug = "product_bug"
    test_bug = "test_bug"
    environment = "environment"
    test_data = "test_data"
    flaky = "flaky"
    unknown = "unknown"


class EvidenceKind(StrEnum):
    """Where a piece of evidence came from."""

    report = "report"
    rerun = "rerun"
    git_diff = "git_diff"
    log = "log"
    probe_replay = "probe_replay"
    preflight = "preflight"
    screenshot = "screenshot"  # what a vision model saw on the failure screenshot
    visual_diff = "visual_diff"  # pixel difference against the last green screenshot
    test_source = "test_source"  # the failing test's own lines, around where it failed
    memory = "memory"  # reads like a failure the team already decided (embedding similarity)


class Evidence(BaseModel):
    """One fact gathered about a failure before any model runs. A verdict cites evidence by its
    index."""

    kind: EvidenceKind
    summary: str  # one line a human can read
    excerpt: str = ""  # the exact lines (already redacted)
    ref: str | None = None  # file path, commit, log query, trace step
    image: str | None = None  # local path of a screenshot or diff image backing this evidence


class Step(BaseModel):
    """One HTTP call in a flow (from a Playwright trace or a HAR file)."""

    index: int
    method: str
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any | None = None
    status: int | None = None
    response: Any | None = None


class Flow(BaseModel):
    """The request chain behind a test or a recording."""

    name: str
    steps: list[Step] = Field(default_factory=list)
    # variable name -> where it comes from, e.g. "order_id" -> "step2:$.data.id"
    variables: dict[str, str] = Field(default_factory=dict)


class Verdict(BaseModel):
    """What the reader model (or a rule) concluded about a failure, and the ticket fields
    it wrote."""

    category: Category
    confidence: float = Field(ge=0.0, le=1.0)
    root_cause: str
    evidence_used: list[int] = Field(default_factory=list)  # indexes into Case.evidence
    actual_result: str = ""
    expected_result: str = ""
    steps_to_reproduce: str = ""
    environment: str = ""
    suggested_fix: str = ""
    # Share of reader samples that agreed on the category, when the first answer was close
    # to min_confidence and was asked again (see verdict.agent._vote). None: not voted.
    agreement: float | None = None


class DraftKind(StrEnum):
    """What a draft is: a bug ticket, a patch to a test, or a regression test."""

    ticket = "ticket"
    test_patch = "test_patch"
    regression_test = "regression_test"


class Draft(BaseModel):
    """A ticket waiting for a person to approve it. Nothing is filed without approval."""

    kind: DraftKind
    title: str
    body: str
    # The required bug-ticket fields (see CLAUDE.md "Bug ticket drafts").
    description: str = ""
    steps_to_reproduce: str = ""
    actual_result: str = ""
    expected_result: str = ""
    environment: str = ""
    root_cause: str = ""
    suggested_fix: str = ""
    # Local screenshot and diff paths, attached on approval.
    images: list[str] = Field(default_factory=list)
    signature: str = ""  # case signature, filed as a tessella-<signature> label for dedup
    severity: str | None = None
    possible_duplicates: list[str] = Field(default_factory=list)
    # Issues already in Jira that duplicate search matched: {key, summary, status, url, score}
    jira_matches: list[dict] = Field(default_factory=list)
    # Test bugs: a unified diff of the test file from the fixer role, and what checking it
    # showed ("verified: passed 2 of 2 re-runs", "not verified: ...").
    patch: str = ""
    patch_status: str = ""
    # Set when a reviewer changed the draft before filing: who, and Tessella's own text for
    # each field they changed (draft/ticket.py EDITABLE), so the change can be undone.
    edited_by: str = ""
    original: dict[str, str] = Field(default_factory=dict)


class Action(StrEnum):
    """What a reviewer did with a failure."""

    approve = "approve"
    edit = "edit"
    reject = "reject"
    delete = "delete"


class RejectReason(StrEnum):
    """Why a reviewer decided a failure needs no new ticket."""

    not_a_bug = "not_a_bug"
    test_bug = "test_bug"
    environment = "environment"
    test_data = "test_data"
    flaky = "flaky"
    duplicate = "duplicate"
    already_fixed = "already_fixed"  # real, but fixed since: nothing left to file
    wont_fix = "wont_fix"  # real, and the team chose not to fix it
    no_action = "no_action"  # real, but nothing to file: fixed since, or not worth fixing


class Decision(BaseModel):
    """A reviewer's decision on a failure, and the ticket it filed or linked, if any."""

    action: Action
    reason: RejectReason | None = None
    by: str
    at: datetime
    board: str | None = None
    ticket_key: str | None = None
    ticket_url: str | None = None
    # True when approving linked to a ticket that already carried this signature's label,
    # instead of filing a new one. Each such approval is a duplicate that was not created.
    linked_existing: bool = False
    # Approved while the board could not be reached: filed as soon as it can be.
    pending: bool = False


class Case(BaseModel):
    """One failure, everything known about it, and what was decided. Every stage reads and writes
    Cases."""

    id: str
    origin: Origin
    title: str  # test name or finding name
    # What the rerun command's {test_id} becomes: a pytest node id or a Playwright file:line.
    # Empty when the report doesn't say; rerun then resolves one from the title or skips.
    test_id: str = ""
    message: str = ""  # failure message or finding summary
    stack: str = ""
    source: str = ""  # report file or flow name it came from
    # When the test ran, if the report says (Allure does): log lines are read from this window.
    started_at: datetime | None = None
    failed_at: datetime | None = None
    signature: str = ""  # filled by cluster.signature
    severity: str | None = None  # probe findings: info, low, medium, high or critical
    reproduce: str = ""  # probe findings: the request that shows it (a curl line for Schemathesis)
    screenshots: list[str] = Field(default_factory=list)  # local paths, from the report
    flow: Flow | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    verdict: Verdict | None = None
    draft: Draft | None = None
    decision: Decision | None = None
    # Rejected earlier and back in review because new evidence changed the verdict: what was
    # decided, for the reviewer. `recheck_fingerprint` is the evidence last re-checked.
    reopened_from: str = ""
    recheck_fingerprint: str = ""

    def cited_evidence(self) -> list[Evidence]:
        """The evidence the verdict cites. A number outside this case's evidence is skipped: a
        verdict is written for one case's numbered pack and can reach another case."""
        cited = self.verdict.evidence_used if self.verdict else []
        return [self.evidence[i] for i in cited if 0 <= i < len(self.evidence)]

    @staticmethod
    def make_id(*parts: str) -> str:
        """A short, stable id made from the parts that identify a failure (not for security)."""
        return hashlib.sha1("|".join(parts).encode(), usedforsecurity=False).hexdigest()[:12]
