"""The board summary: which failures are already filed, probably filed, new or a person's call."""

from datetime import datetime
from pathlib import Path

from tessella import board
from tessella.board.recall import filed_nothing
from tessella.cluster.signature import normalize
from tessella.config import Settings
from tessella.investigate.gather import keep_screenshots
from tessella.memory.store import Store
from tessella.models import (
    Action,
    Case,
    Category,
    Decision,
    Draft,
    DraftKind,
    Evidence,
    EvidenceKind,
    Origin,
    Verdict,
)
from tessella.pipeline import RunResult


def _case(sig, category=Category.product_bug, draft=True):
    """A judged failure of `category`, with a draft unless draft is False."""
    c = Case(id=sig, origin=Origin.test_failure, title=f"test_{sig}", message="boom", signature=sig)
    c.verdict = Verdict(category=category, confidence=0.9, root_cause="x")
    if draft:
        c.draft = Draft(kind=DraftKind.ticket, title="t", body="b", signature=sig)
    return c


def _filed(key):
    """An approval filed to Jira as `key`."""
    return Decision(action=Action.approve, by="sdet", at=datetime(2026, 10, 18), board="jira",
                    ticket_key=key)


def test_five_bugs_three_known_two_new():
    """Three failures already on the board and two new ones give the right status per group and a
    headline that names the tickets."""
    result = RunResult(clusters={s: [_case(s)] for s in ("a", "b", "c", "d", "e")},
                       decisions={"a": _filed("KAN-7"), "b": _filed("KAN-8"), "c": _filed("KAN-9")})
    rows = {r.signature: r for r in board.classify(result)}
    assert rows["a"].status == board.Status.on_board and rows["a"].tickets == ["KAN-7"]
    assert rows["d"].status == board.Status.new
    assert board.headline(result) == (
        "5 failure clusters: 3 already on the board (KAN-7, KAN-8, KAN-9), no new tickets "
        "needed; 2 new, drafted with all details and waiting for review.")


def test_near_duplicate_and_not_filed_and_no_ticket():
    """A near duplicate is 'probably on the board', a flaky failure is the reviewer's call, an
    approval with no board is decided with a note saying so, and an unjudged failure is pending."""
    result = RunResult(
        clusters={"n": [_case("n")], "f": [_case("f", Category.flaky, draft=False)],
                  "r": [_case("r", draft=False)], "p": [Case(id="p", origin=Origin.test_failure,
                                                             title="t", signature="p")]},
        decisions={"r": Decision(action=Action.approve, by="sdet", at=datetime(2026, 10, 1))},
        jira_matches={"n": [{"key": "KAN-8", "summary": "Cancel returns 500", "score": 0.75}]})
    rows = {r.signature: r for r in board.classify(result)}
    assert rows["n"].status == board.Status.likely_on_board and "KAN-8" in rows["n"].note
    assert rows["f"].status == board.Status.your_call
    assert rows["r"].status == board.Status.decided and "no board was set up then" in rows["r"].note
    assert "by sdet on 01 Oct 2026" in rows["r"].note
    assert "Mark it flaky" in rows["f"].note
    assert rows["p"].status == board.Status.pending
    line = board.headline(result)
    assert "1 probably already on the board (KAN-8)" in line and "1 not analysed yet" in line


def test_an_approval_that_filed_nothing_is_judged_again_once_a_board_exists():
    """An approval that filed nothing is reopened once a board is set up (a filed approval or a
    rejection is not), and the note says what happened before."""
    nothing = Decision(action=Action.approve, by="sdet", at=datetime(2026, 10, 18))
    filed = _filed("KAN-7")
    rejected = Decision(action=Action.reject, by="sdet", at=datetime(2026, 10, 18))
    jira = Settings(board="jira", jira={"url": "https://x.atlassian.net", "project": "KAN"})
    assert filed_nothing(jira, nothing)
    assert not filed_nothing(jira, filed) and not filed_nothing(jira, rejected)
    assert not filed_nothing(Settings(), nothing)  # still no board: the approval stands

    result = RunResult(clusters={"f": [_case("f", Category.flaky, draft=False)]},
                       reopened={"f": nothing})
    note = board.classify(result)[0].note
    assert note.startswith("approved by sdet on 18 Oct 2026 with no board, so nothing was filed")
    assert "Mark it flaky" in note


def test_a_test_that_fails_differently_is_a_new_question(tmp_path):
    """The case id is the test; a decision belongs to one failure (signature). When the same
    test later fails another way, the old decision must not hide or block the new failure."""

    store = Store(str(tmp_path / "t.sqlite"))
    old = _case("c1")
    old.signature = "oldsig"
    store.save_case(old)
    store.record(old, Decision(action=Action.approve, by="sdet", at=datetime(2026, 10, 18)))
    assert store.decided("c1") and store.open_cases() == []

    new = old.model_copy(update={"signature": "newsig", "message": "took 1.15s"})
    store.save_case(new)
    assert not store.decided("c1") and [c.id for c in store.open_cases()] == ["c1"]
    assert store.record(new, Decision(action=Action.reject, by="sdet", at=datetime(2026, 11, 6)))
    assert store.decided("c1") and store.last_decision("oldsig").action == Action.approve
    reopened = Store(str(tmp_path / "t.sqlite"))  # reopening runs the dedupe; both survive
    assert reopened.last_decision("newsig").action == Action.reject
    assert reopened.last_decision("oldsig").action == Action.approve


def test_a_recalled_failure_from_a_moved_test_keeps_its_verdict(tmp_path):
    """A failure is found by its signature even when the test moved and got a new id, with its
    verdict."""
    store = Store(str(tmp_path / "t.sqlite"))
    old = _case("oldid")
    old.signature = "sig"
    store.save_case(old)
    assert store.get_case("newid") is None
    found = store.case_with_signature("sig")
    assert found.id == "oldid" and found.verdict.category == Category.product_bug


def test_a_measured_time_does_not_change_the_failures_identity():
    """Measured times in a message do not change the failure's identity, but a configured timeout
    does."""
    a = normalize("AssertionError: recommendations took 1.15s, budget is 0.80s")
    assert a == normalize("AssertionError: recommendations took 0.91s, budget is 0.80s")
    assert normalize("took 812ms") == normalize("took 95ms")
    # A configured timeout is part of the failure, and filed tickets are labelled by it.
    assert "3000ms" in normalize("Page.click: Timeout 3000ms exceeded.")


def test_screenshots_survive_the_report_being_rebuilt(tmp_path):
    """Screenshots are copied next to the store, so they survive the report folder being rebuilt; a
    file already missing is left as it was."""
    shot = tmp_path / "report" / "a.png"
    shot.parent.mkdir()
    shot.write_bytes(b"png")
    s = Settings(storage={"path": str(tmp_path / "db" / "t.sqlite")})
    case = _case("c1", draft=False)
    case.screenshots = [str(shot), "gone.png"]
    case.evidence = [Evidence(kind=EvidenceKind.visual_diff, summary="d", image=str(shot))]
    keep_screenshots(case, s)
    shot.unlink()
    assert Path(case.screenshots[0]).read_bytes() == b"png"
    assert case.screenshots[1] == "gone.png"  # already missing: left as it was
    assert Path(case.evidence[0].image).is_file()
