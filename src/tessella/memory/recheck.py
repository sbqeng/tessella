"""A rejected failure that comes back: is there anything new to judge it on?"""

from __future__ import annotations

import hashlib

from tessella.config import Settings
from tessella.models import Action, Case, Decision, Evidence, EvidenceKind, RejectReason

_FINAL = (RejectReason.duplicate, RejectReason.wont_fix, RejectReason.no_action)
_CHANGES = (EvidenceKind.rerun, EvidenceKind.test_source, EvidenceKind.git_diff)


def worth_rechecking(settings: Settings, past: Decision, use_model: bool) -> bool:
    """A rejected failure that came back gets another look, unless it duplicates a ticket."""
    return (use_model and settings.memory.recheck_rejected and past.action == Action.reject
            and past.reason not in _FINAL)


def fingerprint(case: Case) -> str:
    """What could be new about a failure: its re-runs, its test and the code diff."""
    parts = sorted((str(e.kind), e.summary if e.kind == EvidenceKind.rerun else e.excerpt)
                   for e in case.evidence if e.kind in _CHANGES)
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def said(past: Decision) -> str:
    """The earlier rejection in words, e.g. "rejected as flaky on 12 Dec 2026"."""
    reason = f" as {str(past.reason).replace('_', ' ')}" if past.reason else ""
    return f"rejected{reason} on {past.at:%d %b %Y}"


def rejection(past: Decision, signature: str) -> Evidence:
    """The earlier rejection, for the model to weigh against what is known now."""
    return Evidence(kind=EvidenceKind.memory, summary=f"A reviewer {said(past)}",
                    excerpt="The evidence has changed since that decision. Judge the failure on "
                            "the evidence as it is now.", ref=signature)
