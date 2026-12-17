"""What a triage means for the board, in one sentence and one line per cluster: which
failures are already filed (no new ticket needed), which probably are (a near-duplicate in
Jira), which are new drafts waiting for review, and which need a person's call.

Read from a finished RunResult; it calls nothing, so triage, CI and JSON all say the same."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum

from tessella.models import Action, Case, Category
from tessella.words import plural


class Status(StrEnum):
    """Where one failure stands with the board, as the run summary reports it."""

    on_board = "on_board"  # filed earlier: this failure's ticket exists, no new ticket
    likely_on_board = "likely_on_board"  # new draft, but an issue in Jira reads like it
    new = "new"  # a new bug, drafted and waiting for review
    decided = "decided"  # decided earlier without a ticket (rejected, or approved before a board)
    your_call = "your_call"  # flaky/environment/test data/unknown: shown, never filed
    pending = "pending"  # no verdict (--no-model) or not analysed


_PAST = {Action.approve: "approved", Action.reject: "rejected", Action.edit: "edited",
         Action.delete: "deleted"}


@dataclass
class Row:
    """One failure cluster's status, its tickets and a note for the summary."""

    signature: str
    status: Status
    tickets: list[str] = field(default_factory=list)  # existing ticket keys, best first
    note: str = ""
    category: str = ""  # your_call rows: flaky, environment, test_data or unknown


def _decided_row(sig: str, past) -> Row:
    """A cluster with a decision that stands: on the board when it has a ticket, else decided,
    with who decided what, when, and what happens next."""
    if past.ticket_key and past.action == Action.approve:
        return Row(sig, Status.on_board, [past.ticket_key],
                   f"already filed as {past.ticket_key}: no new ticket needed")
    what = _PAST.get(past.action, str(past.action))
    if past.reason:
        what += f" as {str(past.reason).replace('_', ' ')}"
    when = f" by {past.by} on {past.at:%d %b %Y}" if past.by else f" on {past.at:%d %b %Y}"
    if past.action == Action.reject:
        tail = "; it stays closed (tessella forget " + sig[:8] + " to review it again)"
    elif past.pending:
        tail = "; it will be filed when the board can be reached"
    else:
        tail = ("; no ticket was filed because no board was set up then. If it fails this "
                "way again with a board set up, triage judges it afresh")
    return Row(sig, Status.decided, note=f"{what}{when}{tail}")


def _reopened_note(reopened) -> str:
    """Why a decided failure is back for review, said before its note: new evidence changed a
    rejection, or an approval that filed nothing is judged again."""
    if reopened is None:
        return ""
    if reopened.action == Action.reject:
        return (f"rejected as {str(reopened.reason).replace('_', ' ')} on {reopened.at:%d %b %Y}, "
                "but new evidence changed the verdict: ")
    return (f"approved by {reopened.by} on {reopened.at:%d %b %Y} with no board, so nothing "
            "was filed; judged again now: ")


def _open_row(sig: str, lead: Case, matches: list[dict], before: str) -> Row:
    """A cluster waiting for a person: probably on the board, a new draft (bug or flaky), a
    person's call, or not analysed yet."""
    verdict = lead.verdict
    if lead.draft and matches:
        best = matches[0]
        return Row(sig, Status.likely_on_board, [m["key"] for m in matches],
                   before + f"probably already {best['key']} ({best['summary'][:60]}, "
                   f"score {best['score']}): mark it duplicate unless it differs")
    if lead.draft and verdict and verdict.category == Category.flaky:
        return Row(sig, Status.new, category="flaky", note=before + (
            f"{verdict.root_cause[:120].rstrip('.')}. A draft is ready: approve it to track this test, "
            "or mark it flaky to close it"))
    if lead.draft:
        return Row(sig, Status.new, note=before + "new bug: draft ready, approve to file it")
    if verdict and verdict.category not in (Category.product_bug, Category.test_bug):
        return Row(sig, Status.your_call, note=before + _call(verdict), category=str(verdict.category))
    return Row(sig, Status.pending, note="not analysed yet")


def classify(result) -> list[Row]:
    """One Row per cluster. `result` needs `clusters`, `decisions` (for each signature, the decision
    that stands) and `jira_matches`: a RunResult, or the report's view of the store."""
    rows = []
    for sig, members in result.clusters.items():
        lead: Case = members[0]
        past = result.decisions.get(sig)
        if past is not None:
            rows.append(_decided_row(sig, past))
            continue
        before = _reopened_note(getattr(result, "reopened", {}).get(sig))
        matches = result.jira_matches.get(sig) or (lead.draft.jira_matches if lead.draft else [])
        rows.append(_open_row(sig, lead, matches, before))
    return rows


_CALL = {
    Category.flaky: "flaky: re-runs disagree, so nothing to file. Mark it flaky to close it, "
                    "or fix the test's timing",
    Category.environment: "environment problem, not a code bug: nothing to file. Mark it "
                          "as environment once the environment is fixed",
    Category.test_data: "test data problem: nothing to file. Mark it as test data, or fix the data",
    Category.unknown: "not enough evidence to call it: open it, read the evidence, and decide",
}


def _call(v) -> str:
    """What a person should do with a failure that is not a bug ticket, in plain words."""
    return f"{_CALL.get(v.category, str(v.category))} ({v.confidence:.0%} sure)"


def _on_board_parts(by: dict) -> list[str]:
    """The headline's parts about failures already, or probably, on the board."""
    parts = []
    known = by[Status.on_board]
    if known:
        keys = ", ".join(r.tickets[0] for r in known)
        parts.append(f"{len(known)} already on the board ({keys}), no new "
                     f"{'ticket' if len(known) == 1 else 'tickets'} needed")
    likely = by[Status.likely_on_board]
    if likely:
        keys = ", ".join(r.tickets[0] for r in likely)
        parts.append(f"{len(likely)} probably already on the board ({keys}): "
                     "check the draft before filing")
    return parts


def _waiting_parts(by: dict) -> list[str]:
    """The headline's parts about what waits for a person: new drafts, flaky drafts, calls
    to make, earlier decisions, and what is not analysed."""
    parts = []
    bugs = [r for r in by[Status.new] if r.category != "flaky"]
    if bugs:
        parts.append(f"{len(bugs)} new, drafted with all details and waiting for review")
    if len(bugs) < len(by[Status.new]):
        parts.append(f"{len(by[Status.new]) - len(bugs)} flaky, drafted for review")
    if by[Status.your_call]:
        kinds = Counter(r.category.replace("_", " ") or "unknown" for r in by[Status.your_call])
        parts.append(", ".join(f"{n} {k}" for k, n in kinds.most_common())
                     + " (not a bug ticket, nothing filed): needs your decision")
    if by[Status.decided]:
        parts.append(f"{len(by[Status.decided])} decided earlier without a ticket")
    if by[Status.pending]:
        parts.append(f"{len(by[Status.pending])} not analysed yet")
    return parts


def headline(result, rows: list[Row] | None = None) -> str:
    """One plain sentence a reviewer can act on, e.g. '5 bugs: 3 already on the board
    (KAN-7, KAN-8, KAN-9), no new tickets needed; 2 new, drafted and waiting for review.'"""
    rows = classify(result) if rows is None else rows
    by = {s: [r for r in rows if r.status == s] for s in Status}
    parts = _on_board_parts(by) + _waiting_parts(by)
    total = plural(len(rows), "failure cluster")
    if not parts:
        return f"{total}."
    return f"{total}: " + "; ".join(parts) + "."
