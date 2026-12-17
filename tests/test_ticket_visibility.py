"""What became of each failure: the earlier decision and its ticket, in `triage` and in the
queue's "Recently decided" list."""

import json
from datetime import datetime

from starlette.datastructures import URL
from starlette.testclient import TestClient
from typer import testing as typer_testing

from tessella.cli import app
from tessella.cli.triage import ticket_cell
from tessella.config import Settings
from tessella.memory.store import RunRecord, Store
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
    RejectReason,
    Verdict,
)
from tessella.queue.app import create_app, create_reports_app
from tessella.queue.served_reports import reports_address

JUNIT = ('<testsuite timestamp="2026-10-30T10:00:00">'
         '<testcase classname="tests.test_orders" name="test_cancel" time="1">'
         '<failure message="AssertionError: status 500">boom</failure></testcase>'
         '<testcase classname="tests.test_login" name="test_login" time="1">'
         '<failure message="TimeoutError: login button">slow</failure></testcase>'
         '</testsuite>')


def _triage(tmp_path, monkeypatch, *args):
    """Run `tessella triage` on a JUnit report; returns the command's result."""
    monkeypatch.setenv("COLUMNS", "220")
    report = tmp_path / "junit.xml"
    report.write_text(JUNIT)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"storage: {{path: {tmp_path / 't.sqlite'}}}\ninputs: {{traces: []}}\n")
    result = typer_testing.CliRunner().invoke(
        app, ["triage", str(report), "-c", str(cfg), "--no-rerun", "--no-model", *args])
    assert result.exit_code == 0, result.output
    return result.output


def _decide_one(tmp_path) -> Case:
    """Approve the cancel-order failure as KAN-7 on 18 Oct, as the queue would."""
    store = Store(tmp_path / "t.sqlite")
    case = next(c for c in store.open_cases() if "cancel" in c.title)
    store.record(case, Decision(action=Action.approve, by="anna", at=datetime(2026, 10, 18, 9, 30),
                                board="jira", ticket_key="KAN-7",
                                ticket_url="https://x.atlassian.net/browse/KAN-7"))
    return case


def test_triage_table_shows_the_recalled_ticket_and_lists_keys_in_the_header(tmp_path, monkeypatch):
    """After a failure is approved, the next triage's table shows its ticket and date, lists the
    ticket in the header and says how to forget it."""
    first = _triage(tmp_path, monkeypatch)
    assert "0 already decided)" in first and "→ queue" in first
    _decide_one(tmp_path)
    out = _triage(tmp_path, monkeypatch)
    assert "(1 already decided: KAN-7)" in out
    assert "KAN-7 · approved 18 Oct" in out
    assert "tessella forget KAN-7" in out


def test_triage_json_carries_each_decision_and_ticket(tmp_path, monkeypatch):
    """`triage --json` gives each group's decision, ticket, who decided and when, and how many were
    already decided."""
    _triage(tmp_path, monkeypatch)
    case = _decide_one(tmp_path)
    data = json.loads(_triage(tmp_path, monkeypatch, "--json"))
    rows = {r["signature"]: r for r in data["clusters"]}
    done = rows.pop(case.signature)
    assert done["ticket_key"] == "KAN-7"
    assert done["ticket_url"] == "https://x.atlassian.net/browse/KAN-7"
    assert done["decision"] == "approve" and done["decided_by"] == "anna"
    assert done["decided_at"] == "2026-10-18T09:30:00"
    (other,) = rows.values()
    assert other["decision"] is None and other["ticket_key"] is None
    assert data["recalled"] == 1


def test_ticket_cell_links_the_key_and_explains_rejections():
    """The triage table's ticket cell links the ticket for an approval, gives the reason for a
    rejection, and says '→ queue' for a failure not decided yet."""
    lead = Case(id="c", origin=Origin.test_failure, title="t", signature="s")
    approved = ticket_cell(lead, Decision(action=Action.approve, by="a", at=datetime(2026, 10, 18),
                                           ticket_key="KAN-7", ticket_url="https://j/KAN-7"))
    assert approved.plain == "KAN-7 · approved 18 Oct"
    assert approved.spans[0].style.link == "https://j/KAN-7"
    rejected = ticket_cell(lead, Decision(action=Action.reject, by="a", at=datetime(2026, 10, 18),
                                           reason=RejectReason.flaky))
    assert rejected.plain == "rejected 18 Oct (flaky)"
    assert ticket_cell(lead, None).plain == "→ queue"


def _queue(tmp_path):
    """A dashboard app on the test's store, with a client."""
    s = Settings()
    s.storage.path = str(tmp_path / "t.sqlite")
    return TestClient(create_app(s))


def test_queue_recently_decided_shows_test_ticket_and_who(tmp_path):
    """The dashboard shows each decided failure with its test, ticket link and who decided."""
    store = Store(tmp_path / "t.sqlite")
    case = Case(id="c1", origin=Origin.test_failure, title="test_cancel",
                test_id="tests/test_orders.py::test_cancel", message="AssertionError: status 500",
                signature="sigcancel",
                verdict=Verdict(category=Category.product_bug, confidence=0.86, root_cause="x"))
    other = Case(id="c2", origin=Origin.test_failure, title="test_login",
                 message="TimeoutError: login button", signature="siglogin")
    for c in (case, other):
        store.save_case(c)
    store.record(case, Decision(action=Action.approve, by="anna", at=datetime(2026, 10, 18, 9, 30),
                                board="jira", ticket_key="KAN-7",
                                ticket_url="https://x.atlassian.net/browse/KAN-7"))
    store.record(other, Decision(action=Action.reject, by="bob", at=datetime(2026, 10, 18, 10, 0),
                                 reason=RejectReason.flaky))
    store.record_run(RunRecord(failures=3, clusters=2, recalled=2, drafted=0,
                     detail={"sigcancel": 2, "siglogin": 1}))

    page = _queue(tmp_path).get("/").text
    assert "test_cancel" in page
    assert '<a href="https://x.atlassian.net/browse/KAN-7"' in page and ">KAN-7</a>" in page
    assert "already filed as KAN-7" in page
    assert '"by":"anna"' in page and '"by":"bob"' in page and '"reason":"flaky"' in page


def test_queue_says_nothing_about_matches_while_cases_are_open(tmp_path):
    """While failures are still open, the dashboard does not claim they match earlier decisions."""
    store = Store(tmp_path / "t.sqlite")
    store.save_case(Case(id="c1", origin=Origin.test_failure, title="t", signature="s1"))
    store.record_run(RunRecord(failures=1, clusters=1, recalled=0, drafted=0, detail={"s1": 1}))
    assert "match earlier decisions" not in _queue(tmp_path).get("/").text


def test_queue_serves_the_allure_report_and_links_each_failure_to_it(tmp_path, monkeypatch):
    """The Allure report folder from inputs.reports is served by the report server on its own
    port, never by the dashboard, which links each failure to its test there; nothing outside
    that folder is served."""
    monkeypatch.chdir(tmp_path)
    report = tmp_path / "reports" / "allure-report"
    (report / "data" / "test-cases").mkdir(parents=True)
    (report / "index.html").write_text("<html>allure</html>")
    store = Store(tmp_path / "t.sqlite")
    store.save_case(Case(
        id="c1", origin=Origin.test_failure, title="test_x", signature="s1",
        evidence=[Evidence(kind=EvidenceKind.report, summary="Allure status: failed",
                           ref="reports/allure-report/data/test-cases/abc123.json")]))
    s = Settings(storage={"path": str(tmp_path / "t.sqlite")},
                 inputs={"reports": ["reports/allure-report", "missing/"]})
    page = TestClient(create_app(s, reports_port=8485)).get("/").text
    reports = "http://testserver:8485/reports/0/"
    assert f'href="{reports}#categories" target="_blank" rel="noopener">Allure: all failures' in page
    assert f'"allure":"{reports}#testresult/abc123"' in page
    served = TestClient(create_reports_app(s))
    assert served.get("/reports/0/").text == "<html>allure</html>"
    assert served.get("/reports/0/../../t.sqlite").status_code == 404  # only the report folder
    assert TestClient(create_app(s)).get("/reports/0/").status_code == 404  # never on the dashboard


def test_a_test_that_failed_another_way_is_listed_once(tmp_path):
    """A test that failed a new way after an earlier decision is shown as open, not also under
    recently decided."""
    store = Store(tmp_path / "t.sqlite")
    old = Case(id="c1", origin=Origin.test_failure, title="test_slow", signature="old")
    store.save_case(old)
    store.record(old, Decision(action=Action.approve, by="anna", at=datetime(2026, 10, 18)))
    store.save_case(old.model_copy(update={"signature": "new", "message": "took 1.15s"}))
    page = _queue(tmp_path).get("/").text
    assert page.count("test_slow") >= 1 and "Recently decided" not in page


def test_decided_failures_link_to_allure_too(tmp_path, monkeypatch):
    """Decided failures also link to their test in the Allure report."""
    monkeypatch.chdir(tmp_path)
    report = tmp_path / "reports" / "allure-report"
    (report / "data" / "test-cases").mkdir(parents=True)
    (report / "index.html").write_text("<html>allure</html>")
    store = Store(tmp_path / "t.sqlite")
    done = Case(id="c2", origin=Origin.test_failure, title="test_done", signature="s2",
                evidence=[Evidence(kind=EvidenceKind.report, summary="Allure status: failed",
                                   ref="reports/allure-report/data/test-cases/def456.json")])
    store.save_case(done)
    store.record(done, Decision(action=Action.approve, by="anna", at=datetime(2026, 11, 6),
                                ticket_key="KAN-7"))
    s = Settings(storage={"path": str(tmp_path / "t.sqlite")},
                 inputs={"reports": ["reports/allure-report"]})
    page = TestClient(create_app(s)).get("/").text
    assert '"allure":"http://testserver:8485/reports/0/#testresult/def456"' in page


def test_queue_lists_bug_drafts_first(tmp_path):
    """The dashboard lists product bug drafts first, then test bug drafts, then failures with no
    draft."""
    store = Store(tmp_path / "t.sqlite")
    def case(i, category, draft):
        """A judged failure of this category, with or without a draft."""
        return Case(id=i, origin=Origin.test_failure, title=f"test_{i}", signature=f"s{i}",
                    verdict=Verdict(category=category, confidence=0.9, root_cause="x"),
                    draft=Draft(kind=DraftKind.ticket, title=f"title_{i}", body="b") if draft else None)
    for c in (case("flaky1", Category.flaky, False), case("tbug1", Category.test_bug, True),
              case("pbug1", Category.product_bug, True)):
        store.save_case(c)
    page = _queue(tmp_path).get("/").text
    table = page[page.index('<table class="cases">'):]
    assert table.index("test_pbug1") < table.index("test_tbug1") < table.index("test_flaky1")


def test_report_links_use_the_address_the_dashboard_was_opened_at():
    """Report links keep the scheme and host name the browser used for the dashboard, on the
    reports' port, with brackets for an IPv6 address."""
    assert reports_address(URL("https://tessella.lan:8484/"), 8485) == "https://tessella.lan:8485"
    assert reports_address(URL("http://[::1]:8484/report"), 8485) == "http://[::1]:8485"
