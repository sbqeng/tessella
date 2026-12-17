"""`tessella report`: the numbers on the page must match the store, and the page must be safe
to open (test titles are untrusted text) and self-contained (nothing fetched)."""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from starlette.testclient import TestClient
from typer import testing as typer_testing

from tessella import report
from tessella.board import jira
from tessella.cli import app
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
from tessella.pipeline import triage
from tessella.queue.app import create_app
from tessella.report import panels

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 10, 24, 12, 0)


def _settings(tmp_path) -> Settings:
    """Settings whose store and audit log live in the test's folder."""
    s = Settings()
    s.storage.path = str(tmp_path / "t.sqlite")
    s.data_policy.audit_log = str(tmp_path / "calls.jsonl")
    return s


def _case(sig, n, category=Category.product_bug, title=None, draft=True):
    """Failure `n` of cluster `sig`, judged as `category`, with a re-run as evidence and a draft
    unless draft is False."""
    cid = Case.make_id(sig, str(n))
    return Case(
        id=cid, origin=Origin.test_failure, title=title or f"{sig}#t{n}", message="boom",
        signature=sig,
        evidence=[Evidence(kind=EvidenceKind.rerun, summary="rerun")],
        verdict=Verdict(category=category, confidence=0.9, root_cause="rc",
                        evidence_used=[0]),
        draft=Draft(kind=DraftKind.ticket, title="t", body="b") if draft else None,
    )


def _seed(store):
    """Cluster a: 3 failures, approved and filed. b: 1 failure, rejected as flaky.
    c: 2 failures, still open and no draft."""
    for n in range(3):
        store.save_case(_case("a", n))
    store.save_case(_case("b", 0, Category.flaky, draft=False))
    for n in range(2):
        store.save_case(_case("c", n, Category.environment, draft=False))
    store.record(_case("a", 0), Decision(
        action=Action.approve, by="sdet", at=NOW, board="jira", ticket_key="KAN-1",
        ticket_url="https://example.atlassian.net/browse/KAN-1"))
    store.record(_case("b", 0), Decision(
        action=Action.reject, reason=RejectReason.flaky, by="sdet", at=NOW))


def test_build_counts_match_the_store(tmp_path):
    """The report's totals, categories and trust figures match what is in the store, the trust
    figure says two reviews are too few to call a trend, and the largest group comes first."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    _seed(store)
    data = report.build(s, store, now=NOW, project="shop")
    t = data["totals"]
    assert (t["failures"], t["clusters"]) == (6, 3)
    assert (t["approved"], t["rejected"], t["open"], t["filed"]) == (1, 1, 1, 1)
    assert t["drafted"] == 1 and t["drafted_filed"] == 1
    assert data["categories"] == {"product_bug": 1, "flaky": 1, "environment": 1}
    assert data["trust"]["per_category"]["flaky"] == {"approved": 0, "rejected": 1}
    assert data["trust"]["reasons"] == {"flaky": 1}
    assert data["trust"]["enough"] is False  # 2 reviews is not a trend
    # largest cluster first
    assert [c["signature"] for c in data["clusters"]][0] == "a"


def test_empty_store_renders_with_empty_states(tmp_path):
    """With an empty store, every panel shows its empty message and no template placeholder is left
    on the page."""
    s = _settings(tmp_path)
    page = report.render(report.build(s, Store(s.storage.path), now=NOW, project="shop"))
    assert "No failures are stored yet" in page
    assert "No model calls are logged" in page
    assert "Run history starts with your next" in page
    assert "{{" not in page  # no placeholder left behind


def test_run_history_round_trip_and_recurring(tmp_path):
    """Runs are stored and read back with their per-failure counts, and a failure seen in several
    runs is listed as coming back."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    _seed(store)
    store.record_run(RunRecord(6, 3, 0, 1, {"a": 3, "b": 1, "c": 2}, at=NOW - timedelta(days=1)))
    store.record_run(RunRecord(4, 2, 2, 1, {"a": 3, "c": 1}, at=NOW))
    runs = store.runs()
    assert [r["failures"] for r in runs] == [6, 4] and runs[1]["detail"] == {"a": 3, "c": 1}
    data = report.build(s, store, now=NOW)
    assert {r["signature"]: r["runs"] for r in data["recurring"]} == {"a": 2, "c": 2}
    assert "Came back" in report.render(data)


def test_damaged_run_detail_does_not_break_the_report(tmp_path):
    """A run whose detail is not valid JSON is read as empty and the report still renders."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    store.db.execute("INSERT INTO runs (at, failures, clusters, recalled, drafted, detail) "
                     "VALUES ('2026-10-01T00:00:00', 1, 1, 0, 0, 'not json')")
    store.db.commit()
    assert store.runs()[0]["detail"] == {}
    report.render(report.build(s, store, now=NOW))


def test_triage_records_a_run(tmp_path):
    """Each triage records one run with its number of failures and groups."""
    s = _settings(tmp_path)
    s.inputs.reports = [str(FIXTURES / "junit_sample.xml")]
    result = triage(s, rerun=False, use_model=False)
    runs = Store(s.storage.path).runs()
    assert len(runs) == 1
    assert runs[0]["failures"] == len(result.cases) == 3
    assert runs[0]["clusters"] == len(result.clusters)
    assert sum(runs[0]["detail"].values()) == 3


def test_page_escapes_untrusted_titles_and_never_expands_placeholders(tmp_path):
    """A failure title with HTML or template placeholders is shown as plain text."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    store.save_case(_case("x", 0, title='<img src=x onerror=alert(1)> {{cases}} "quoted"'))
    page = report.render(report.build(s, store, now=NOW))
    assert "<img src=x" not in page
    assert "&lt;img src=x onerror=alert(1)&gt; {{cases}}" in page


_HOSTILE = '<img src=x onerror=alert(1)>'


def _hostile_case(sig: str, n: int, category: Category) -> Case:
    """A failure whose every piece of text (title, message, stack, verdict, evidence, draft,
    duplicate matches) is HTML that would run if a page printed it as it is."""
    case = _case(sig, n, category=category)
    text = {name: f"{name} {_HOSTILE}" for name in ("title", "message", "stack", "source", "reproduce")}
    case = case.model_copy(update=text)
    case.evidence = [Evidence(kind=EvidenceKind.log, summary=_HOSTILE, excerpt=_HOSTILE, ref=_HOSTILE)]
    case.verdict = case.verdict.model_copy(update={name: _HOSTILE for name in (
        "root_cause", "actual_result", "expected_result", "steps_to_reproduce", "environment",
        "suggested_fix")})
    case.draft = Draft(kind=DraftKind.ticket, **{name: _HOSTILE for name in (
        "title", "body", "description", "steps_to_reproduce", "actual_result", "expected_result",
        "environment", "root_cause", "suggested_fix", "patch")},
        possible_duplicates=[_HOSTILE], jira_matches=[{"key": _HOSTILE, "url": _HOSTILE, "summary": _HOSTILE, "score": 0.9}])
    return case


def test_no_page_prints_failure_text_as_html(tmp_path):
    """Every text a failure carries comes from test output or a model, so it is untrusted: the
    saved report, the management view and the live dashboard show all of it as plain text, for a
    failure of every category and for a rejected one."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    for n, category in enumerate(Category):
        store.save_case(_hostile_case(f"h{n}", n, category))
    rejected = _hostile_case("r", 99, Category.product_bug)
    store.save_case(rejected)
    store.record(rejected, Decision(action=Action.reject, reason=RejectReason.not_a_bug, by=_HOSTILE, at=NOW))
    pages = [report.render(report.build(s, store, now=NOW)),
             report.render(report.build(s, store, now=NOW), view="management"),
             TestClient(create_app(s)).get("/").text]
    assert all("<img src=x" not in page for page in pages)
    assert "&lt;img src=x" in pages[0] and "&lt;img src=x" in pages[2]  # the text is there, as text


def test_ticket_link_must_be_http(tmp_path):
    """A ticket link that is not http or https (such as `javascript:`) is never put on the page."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    store.save_case(_case("x", 0))
    store.record(_case("x", 0), Decision(
        action=Action.approve, by="sdet", at=NOW, board="jira", ticket_key="KAN-9",
        ticket_url="javascript:alert(1)"))
    page = report.render(report.build(s, store, now=NOW))
    assert "javascript:" not in page and "KAN-9" in page


def test_page_is_self_contained(tmp_path):
    """The report loads nothing from anywhere: no external scripts, styles or fonts, and the only
    link out is the filed ticket."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    _seed(store)
    page = report.render(report.build(s, store, now=NOW))
    assert not re.search(r'<script[^>]+src=|<link[^>]+href=|@import|url\(', page)
    # the only absolute URL is the ticket the reviewer filed
    assert set(re.findall(r"https?://[^\s\"'<>]+", page)) == {
        "https://example.atlassian.net/browse/KAN-1"}


def test_models_panel_reads_the_audit_log(tmp_path):
    """The models panel counts calls, cloud calls, images and calls a person approved from the audit
    log, skipping damaged lines."""
    s = _settings(tmp_path)
    rec = {"at": "2026-10-20T10:00:00+00:00", "role": "reader", "location": "local",
           "provider": "ollama", "model": "qwen3.5:4b", "host": "localhost:11434",
           "data_classes": ["evidence_excerpts"], "chars": 100, "images": 0,
           "sha256": "x", "approved_by_human": False}
    Path(s.data_policy.audit_log).write_text(
        json.dumps(rec) + "\nnot json\n" + json.dumps({**rec, "role": "vision", "images": 1}) + "\n")
    store = Store(s.storage.path)
    m = report.build(s, store, now=NOW)["models"]
    assert (m["calls"], m["cloud_calls"], m["images"]) == (2, 0, 1)  # the damaged line is skipped
    assert "0</p>" in report.render(report.build(s, store, now=NOW))

    cloud = {**rec, "role": "fixer", "location": "cloud", "host": "api.example.com",
             "approved_by_human": True}
    with open(s.data_policy.audit_log, "a") as f:
        f.write(json.dumps(cloud) + "\n")
    m = report.build(s, store, now=NOW)["models"]
    assert (m["cloud_calls"], m["human_approved"]) == (1, 1)
    assert "went to a cloud model" in report.render(report.build(s, store, now=NOW))


def test_report_command_writes_the_page(tmp_path):
    """`tessella report` writes the page to the file given."""
    cfg = tmp_path / "t.yaml"
    cfg.write_text(f"storage:\n  path: {tmp_path}/db.sqlite\n"
                   f"data_policy:\n  audit_log: {tmp_path}/audit.jsonl\n")
    out = tmp_path / "out" / "r.html"
    result = typer_testing.CliRunner().invoke(app, ["report", "-c", str(cfg), "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert "Tessella" in out.read_text()


def _page(tmp_path, live=False):
    """The report page of the seeded store, as the live dashboard or as a saved file."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    _seed(store)
    return report.render(report.build(s, store, now=NOW, project="shop"),
                         live=report.LivePage() if live else None)


def test_live_flag_links_back_to_the_queue(tmp_path):
    """Only the page the dashboard serves is marked live; a saved file is not."""
    assert 'data-live="false"' in _page(tmp_path) and 'href="/"' not in _page(tmp_path)
    live = _page(tmp_path, live=True)
    assert 'data-live="true"' in live and "Review queue" not in live


def test_every_panel_can_be_hidden_and_reordered(tmp_path):
    """Every panel is on the page and has a row in the customize drawer to hide it or move it."""
    page = _page(tmp_path)
    for pid, title in report.PANELS:
        assert f'data-panel="{pid}"' in page, pid  # the panel itself
        assert f'data-panel-row="{pid}"' in page, pid  # its row in the Customize drawer
        assert f'data-move="up" data-for="{pid}"' in page and f'data-show="{pid}"' in page


def test_funnel_tiles_stand_for_several_when_there_are_many():
    """With many failures, each funnel tile stands for several, and the sentence says how much
    reading grouping saved."""
    t = {"failures": 200, "clusters": 10, "drafted": 5, "drafted_approved": 3,
         "drafted_filed": 2, "decided": 0, "drafted_reviewed": 0}
    body, take = panels.funnel(t)
    assert "Each tile stands for 5." in body
    assert body.count("<i></i>") == 40 + 2 + 1 + 1 + 1  # 200/5, 10/5, then 5, 3, 2 round up
    assert take == "A person reads 10 clusters instead of 200 failures."


def test_funnel_says_so_when_grouping_saved_nothing():
    """When every failure is its own group, the funnel says grouping saved nothing."""
    t = {"failures": 3, "clusters": 3, "drafted": 1, "drafted_approved": 1,
         "drafted_filed": 1, "decided": 1, "drafted_reviewed": 1}
    body, take = panels.funnel(t)
    assert "Each tile stands for" not in body
    assert take == "Every failure was its own cluster, so grouping saved nothing here."


def test_queue_serves_the_live_report(tmp_path):
    """The dashboard serves the report, and a decision made there shows on the next page load
    without rebuilding anything."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    _seed(store)
    app = create_app(s)
    client = TestClient(app)
    first = client.get("/report")
    assert first.status_code == 200 and 'data-live="true"' in first.text
    assert "1 approved, 1 rejected." in first.text and "1 still waiting" in first.text
    # a decision made in the queue shows up on the next load, without rebuilding anything
    client.post(f"/cases/{_case('c', 0).id}/decide", data={"action": "approve", "csrf": app.state.csrf})
    assert "2 approved, 1 rejected." in client.get("/report").text
    assert client.get("/").text.count('data-live="true"') == 1  # the dashboard is the home page


def test_failures_table_says_what_is_already_filed_and_what_is_new(tmp_path):
    """The failures table says for each group whether it is already on the board, probably on the
    board, new or the reviewer's call, lists stored failures missing from the latest run last,
    and escapes titles."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    _seed(store)
    near = _case("d", 0, title="test_cancel <b>x</b>")
    near.draft.jira_matches = [{"key": "KAN-8", "summary": "Cancel returns 500", "score": 0.75,
                                "url": "https://example.atlassian.net/browse/KAN-8"}]
    store.save_case(near)
    store.save_case(_case("e", 0))
    store.save_case(_case("old", 0))  # stored, but not in the latest run
    store.record_run(RunRecord(failures=8, clusters=5, recalled=2, drafted=2,
                     detail={"a": 3, "b": 1, "c": 2, "d": 1, "e": 1}))
    data = report.build(s, store, now=NOW, project="shop")
    st = data["board"]["status"]
    assert st["a"]["status"] == "on_board" and st["a"]["links"][0]["key"] == "KAN-1"
    assert st["d"]["status"] == "likely_on_board" and st["d"]["links"][0]["key"] == "KAN-8"
    assert st["e"]["status"] == "new" and st["c"]["status"] == "your_call"
    assert st["old"]["latest"] is False and data["board"]["failures"] == 8
    assert data["board"]["headline"].startswith("5 failure clusters: 1 already on the board (KAN-1)")
    page = report.render(data)
    assert len(re.findall(r'<section[^>]* data-panel="', page)) == len(report.PANELS)  # once each
    assert "Probably on the board" in page and "Not in the latest run" in page
    assert page.index('data-case="' + _case("e", 0).id) < page.index("Not in the latest run")
    assert ('<h1>Review 2 drafts (1 may already be on the board) and decide 1 failure that is '
            'not a bug ticket.</h1>') in page
    assert 'class="kpis"' in page and 'role="tablist"' in page
    assert "<b>x</b>" not in page  # titles are escaped
    short = report.render(data, view="management")
    assert 'class="kpis"' not in short and 'role="tablist"' not in short


def test_every_panel_sits_in_one_tab_and_has_a_menu(tmp_path):
    """Every panel belongs to exactly one tab and has its own menu."""
    assert sorted(p for _, _, pids in report.TABS for p in pids) == sorted(p for p, _ in report.PANELS)
    s = _settings(tmp_path)
    page = report.render(report.build(s, Store(s.storage.path), now=NOW))
    for pid, _ in report.PANELS:
        assert f'data-menu="{pid}"' in page


def test_board_view_is_read_only_in_a_saved_file_and_decides_on_the_live_page(tmp_path):
    """In a saved report the board view cannot be dragged and carries no token; on the live page
    dropping a card sends the dashboard's decide request with the form token."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    _seed(store)
    store.record_run(RunRecord(failures=6, clusters=3, recalled=0, drafted=1, detail={"a": 3, "b": 1, "c": 2}))
    saved = report.render(report.build(s, store, now=NOW))
    assert 'data-fview-pane="board"' in saved and 'class="kanban"' in saved
    assert 'draggable="true"' not in saved.split('class="kanban"')[1].split("</section></div>")[0]
    assert 'data-csrf=""' in saved and 'class="drops"' not in saved and "Read-only" in saved

    app = create_app(s)
    client = TestClient(app)
    live = client.get("/report").text
    assert f'data-csrf="{app.state.csrf}"' in live and 'class="drops"' in live
    assert 'data-decide="' in live  # a keyboard way to decide each waiting card
    short = client.get("/report?view=management").text
    assert app.state.csrf not in short  # the short page has no board, so no token
    # What a drop sends: the queue's own decide endpoint, with the token.
    waiting = _case("c", 0, Category.environment, draft=False)
    r = client.post(f"/cases/{waiting.id}/decide", data={"action": "reject", "reason": "environment",
                                                         "csrf": app.state.csrf},
                    follow_redirects=False)
    assert r.status_code == 303 and Store(s.storage.path).decided(waiting.id)


def test_the_drawer_carries_the_draft_a_card_would_file(tmp_path):
    """A failure's details carry the draft that approving it would file."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    case = _case("n", 0)
    case.draft.steps_to_reproduce = "1. open cart"
    store.save_case(case)
    d = report.build(s, store, now=NOW)["details"][case.id]["draft"]
    assert d["title"] == "t" and d["steps"] == "1. open cart"


def test_a_board_that_refuses_the_ticket_says_why_and_records_nothing(tmp_path, monkeypatch):
    """When Jira refuses the ticket, the dashboard shows Jira's reason and records no decision."""
    s = _settings(tmp_path)
    s.board = "jira"
    store = Store(s.storage.path)
    case = _case("n", 0)
    store.save_case(case)

    def refuse(*a, **kw):
        """Stand in for Jira refusing the issue type."""
        raise RuntimeError("Jira rejected the issue (400): issuetype: invalid")

    monkeypatch.setattr(jira, "create_or_link", refuse)
    app = create_app(s)
    r = TestClient(app).post(f"/cases/{case.id}/decide",
                             data={"action": "approve", "csrf": app.state.csrf}, follow_redirects=False)
    assert r.status_code == 502 and "issuetype: invalid" in r.text
    assert not Store(s.storage.path).decided(case.id)
