"""CI's results reach a laptop, decisions travel back, and rejected failures get a second look."""

import base64
import html as h
import io
import json
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from PIL import Image
from starlette.testclient import TestClient

from tessella import board, pipeline
from tessella.board import jira
from tessella.board.recall import filed_nothing
from tessella.ci import artifacts as ci_artifacts
from tessella.ci import comment as ci_comment
from tessella.ci import drafts_page as drafts
from tessella.ci import email as ci_email
from tessella.ci import review
from tessella.config import Settings
from tessella.draft.ticket import edit, ticket
from tessella.investigate import gather as evidence
from tessella.memory import decisions_file
from tessella.memory.store import Store
from tessella.models import (
    Action,
    Case,
    Category,
    Decision,
    Evidence,
    EvidenceKind,
    Origin,
    RejectReason,
    Verdict,
)
from tessella.queue import housekeeping
from tessella.queue.app import create_app
from tessella.verdict import judging

NOW = datetime(2026, 11, 9, 10, 0)


def _case(cid="c1", sig="sig", verdict=True):
    """A failure, judged as a product bug unless verdict is False."""
    c = Case(id=cid, origin=Origin.test_failure, title="test_total", message="1 != 2", signature=sig)
    if verdict:
        c.verdict = Verdict(category=Category.product_bug, confidence=0.9, root_cause="rounding")
    return c


def _settings(tmp_path):
    """Settings with the store in the test's folder, which is also the repository."""
    s = Settings()
    s.storage.path = str(tmp_path / "local" / "tessella.sqlite")
    s.inputs.repo = str(tmp_path)
    return s


def _rejected(reason=RejectReason.not_a_bug, at=NOW):
    """A rejection with this reason, at this time."""
    return Decision(action=Action.reject, reason=reason, by="", at=at)


def _database(tmp_path, *cases):
    """A CI database holding these cases, exported as the tessella-db artifact holds it."""
    path = tmp_path / "ci.sqlite"
    store = Store(path)
    for c in cases:
        store.save_case(c)
    target = tmp_path / "exported.sqlite"
    target.unlink(missing_ok=True)
    store.snapshot(target)
    store.db.close()
    return target


def _zip(files):
    """A zip archive with these files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


# -- the snapshot ---------------------------------------------------------------------------


def test_snapshot_is_one_complete_file(tmp_path):
    """The CI snapshot is a single SQLite file that already holds the saved failure, so one download
    is enough."""
    db = _database(tmp_path, _case())
    assert sqlite3.connect(db).execute("select count(*) from cases").fetchone() == (1,)


# -- downloading from each CI ---------------------------------------------------------------


@pytest.fixture
def artifact(tmp_path):
    """A tessella-db artifact: the database, a screenshot and a file that must be ignored."""
    return _zip({"tessella.sqlite": _database(tmp_path, _case()).read_bytes(),
                 "screenshots/c1/shot.png": b"png", "notes/other.txt": b"ignored"})


@respx.mock
def test_github_follows_the_redirect_without_the_token(tmp_path, artifact, monkeypatch):
    """A GitHub artifact download follows GitHub's redirect to its storage host, keeps only
    Tessella's files, and never sends the GitHub token to that storage host."""
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    respx.get("https://api.github.com/repos/o/r/actions/runs/9/artifacts").respond(
        json={"artifacts": [{"expired": False, "archive_download_url": "https://api.github.com/zip/1"}]})
    respx.get("https://api.github.com/zip/1").respond(302, headers={"location": "https://x.blob.core.windows.net/a"})
    blob = respx.get("https://x.blob.core.windows.net/a").respond(content=artifact)
    out = tmp_path / "got"
    out.mkdir()
    ci_artifacts.fetch("https://github.com/o/r/actions/runs/9", out)
    assert (out / "tessella.sqlite").is_file() and (out / "screenshots/c1/shot.png").read_bytes() == b"png"
    assert not (out / "notes").exists()
    assert "authorization" not in blob.calls[0].request.headers


@respx.mock
def test_a_redirect_to_an_unknown_host_is_refused(tmp_path, monkeypatch):
    """A download that redirects to a host that is not GitHub's known storage is refused, so a link
    cannot send Tessella anywhere it likes."""
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    respx.get("https://api.github.com/repos/o/r/actions/runs/9/artifacts").respond(
        json={"artifacts": [{"expired": False, "archive_download_url": "https://api.github.com/zip/1"}]})
    respx.get("https://api.github.com/zip/1").respond(302, headers={"location": "https://evil.example/a"})
    with pytest.raises(RuntimeError, match="refused a redirect"):
        ci_artifacts.fetch("https://github.com/o/r/actions/runs/9", tmp_path)


@respx.mock
def test_gitlab_finds_the_job_with_artifacts(tmp_path, artifact, monkeypatch):
    """For a GitLab pipeline link, Tessella finds the job that has artifacts and downloads them with
    the GitLab token header."""
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    base = "https://gl.example/api/v4/projects/g%2Fp"
    respx.get(f"{base}/pipelines/5/jobs").respond(json=[{"id": 1, "artifacts": []},
                                                        {"id": 2, "artifacts": [{"file_type": "archive"}]}])
    route = respx.get(f"{base}/jobs/2/artifacts").respond(content=artifact)
    ci_artifacts.fetch("https://gl.example/g/p/-/pipelines/5", tmp_path, ["gl.example"])
    assert route.calls[0].request.headers["private-token"] == "t" and (tmp_path / "tessella.sqlite").is_file()


@respx.mock
def test_azure_devops(tmp_path, artifact, monkeypatch):
    """For an Azure DevOps build link, Tessella downloads the build's artifact with the personal
    access token as Basic authentication."""
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "pat")
    respx.get("https://dev.azure.com/org/proj/_apis/build/builds/7/artifacts").respond(
        json={"resource": {"downloadUrl": "https://a1.artifacts.visualstudio.com/x?format=zip"}})
    route = respx.get("https://a1.artifacts.visualstudio.com/x").respond(
        content=_zip({"tessella-db/tessella.sqlite": _database(tmp_path, _case()).read_bytes()}))
    ci_artifacts.fetch("https://dev.azure.com/org/proj/_build/results?buildId=7&view=results", tmp_path)
    expected = "Basic " + base64.b64encode(b":pat").decode()
    assert route.calls[0].request.headers["authorization"] == expected and (tmp_path / "tessella.sqlite").is_file()


@respx.mock
def test_jenkins_including_folders(tmp_path, artifact, monkeypatch):
    """For a Jenkins build link, including jobs inside folders, Tessella downloads the build's
    archived artifacts."""
    monkeypatch.setenv("JENKINS_USER", "u")
    monkeypatch.setenv("JENKINS_TOKEN", "t")
    route = respx.get("https://ci.example/job/team/job/app/12/artifact/*zip*/archive.zip").respond(content=artifact)
    ci_artifacts.fetch("https://ci.example/job/team/job/app/12/console", tmp_path, ["ci.example"])
    assert route.called and (tmp_path / "tessella.sqlite").is_file()


@respx.mock
def test_circleci(tmp_path, monkeypatch):
    """For a CircleCI job link, Tessella downloads only the snapshot file from the job's artifacts
    and skips the others."""
    monkeypatch.setenv("CIRCLE_TOKEN", "t")
    db = _database(tmp_path, _case()).read_bytes()
    respx.get("https://circleci.com/api/v2/project/gh/o/r/44/artifacts").respond(json={"items": [
        {"path": "tessella-db/tessella.sqlite", "url": "https://output.circle-artifacts.com/a"},
        {"path": "other.log", "url": "https://output.circle-artifacts.com/skip"}]})
    respx.get("https://output.circle-artifacts.com/a").respond(content=db)
    ci_artifacts.fetch("https://app.circleci.com/pipelines/github/o/r/3/workflows/abc/jobs/44", tmp_path)
    assert (tmp_path / "tessella.sqlite").is_file()


def test_any_other_ci_by_file(tmp_path):
    """For any other CI, a path to the downloaded snapshot file is enough."""
    db = _database(tmp_path, _case())
    out = tmp_path / "out"
    out.mkdir()
    ci_artifacts.fetch(str(db), out)
    assert (out / "tessella.sqlite").is_file()


def test_missing_token_says_which_one(tmp_path, monkeypatch):
    """When the token a provider needs is not set, the error names the environment variable to set."""
    for name in ("AZURE_DEVOPS_PAT", "AZURE_DEVOPS_EXT_PAT"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ci_artifacts.NoAccess, match="AZURE_DEVOPS_PAT"):
        ci_artifacts.fetch("https://dev.azure.com/o/p/_build/results?buildId=1", tmp_path)


def test_unknown_link_and_a_file_that_is_not_a_database(tmp_path):
    """A link from an unknown CI explains how to download the snapshot by hand, and a file that is
    not SQLite is refused."""
    with pytest.raises(ValueError, match="Download the"):
        ci_artifacts.fetch("https://example.com/whatever", tmp_path)
    bad = tmp_path / "bad.sqlite"
    bad.write_text("not sqlite")
    out = tmp_path / "o"
    out.mkdir()
    with pytest.raises(ValueError, match="not a database"):
        ci_artifacts.fetch(str(bad), out)


def test_archive_cannot_write_outside_the_folder(tmp_path):
    """Files in a downloaded archive whose names climb out of the target folder (`../`) are never
    written."""
    out = tmp_path / "o"
    out.mkdir()
    db = _database(tmp_path, _case()).read_bytes()
    blob = tmp_path / "a.zip"
    blob.write_bytes(_zip({"tessella.sqlite": db, "screenshots/../../evil.png": b"x", "screenshots/../evil/x.png": b"x"}))
    ci_artifacts.fetch(str(blob), out)
    assert not (tmp_path / "evil.png").exists() and not list(out.rglob("evil*"))


# -- loading into the laptop's store ------------------------------------------------------------


def test_load_merges_and_moves_screenshots_here(tmp_path):
    """Loading a CI run merges its failures into the local store and copies their screenshots next
    to it, so the paths work on this laptop."""
    shot = "/home/runner/work/.tessella/screenshots/c1/shot.png"
    case = _case()
    case.screenshots = [shot]
    folder = tmp_path / "artifact"
    (folder / "screenshots/c1").mkdir(parents=True)
    (folder / "screenshots/c1/shot.png").write_bytes(b"png")
    (folder / "tessella.sqlite").write_bytes(_database(tmp_path, case).read_bytes())
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    assert review.load(s, store, str(folder))["cases"] == 1
    path = Path(store.get_case("c1").screenshots[0])
    assert path.read_bytes() == b"png" and path.is_relative_to(Path(s.storage.path).parent)


def test_load_drops_image_paths_the_run_did_not_send(tmp_path):
    """A downloaded run that names an image on this laptop (one it did not send) cannot get it
    shown in the queue or uploaded with a ticket: the path is dropped on load."""
    private = tmp_path / "private.png"
    private.write_bytes(b"secret")
    case = _case()
    case.screenshots = [str(private)]
    folder = tmp_path / "artifact"
    folder.mkdir()
    (folder / "tessella.sqlite").write_bytes(_database(tmp_path, case).read_bytes())
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    review.load(s, store, str(folder))
    assert store.get_case("c1").screenshots == []


def test_a_newer_run_updates_an_undecided_case_but_not_an_edited_one(tmp_path):
    """A newer CI run replaces the verdict of a failure nobody decided yet, but never overwrites a
    draft a reviewer edited; merging twice changes nothing."""
    s = _settings(tmp_path)
    store = Store(s.storage.path)
    old = _case()
    old.verdict.root_cause = "old"
    store.save_case(old)
    new = _case()
    new.verdict.root_cause = "new"
    store.db.execute("UPDATE cases SET created_at = '2000-01-01'")
    store.db.commit()
    db = _database(tmp_path, new)
    store.merge_from(db)
    assert store.get_case("c1").verdict.root_cause == "new"
    assert store.merge_from(db) == {k: 0 for k in store.merge_from(db)}  # still idempotent
    mine = store.get_case("c1")
    mine.draft = ticket(mine)
    edit(mine, {"root_cause": "my words"}, "anna")
    store.save_case(mine)
    store.db.execute("UPDATE cases SET created_at = '2000-01-01'")
    store.db.commit()
    store.merge_from(db)
    assert store.get_case("c1").draft.root_cause == "my words"


# -- the decisions file -------------------------------------------------------------------------


@pytest.fixture
def real_file(monkeypatch):
    """Turn the decisions file on for this test (tests run with it off)."""
    monkeypatch.setattr(decisions_file, "ENABLED", True)


def test_file_holds_ids_and_decisions_only(tmp_path, real_file):
    """The decisions file keeps only ids, the decision and the ticket: no log lines and no reviewer
    names."""
    s = _settings(tmp_path)
    case = _case()
    case.message = "secret log line"
    decisions_file.save(s, case, Decision(action=Action.approve, by="anna", at=NOW, board="jira", ticket_key="KAN-1"))
    text = (tmp_path / "tessella-decisions.jsonl").read_text()
    assert json.loads(text) == {"case_id": "c1", "signature": "sig", "action": "approve", "board": "jira",
                                "ticket_key": "KAN-1", "at": NOW.isoformat()}
    assert "secret" not in text and "anna" not in text


def test_a_new_decision_replaces_the_line_and_forget_removes_it(tmp_path, real_file):
    """A failure keeps one line in the decisions file: a new decision replaces it, and forgetting
    the failure removes it."""
    s = _settings(tmp_path)
    decisions_file.save(s, _case(), _rejected())
    decisions_file.save(s, _case(), Decision(action=Action.approve, by="a", at=NOW, ticket_key="KAN-1"))
    decisions_file.save(s, _case("c2", "other"), _rejected())
    lines = (tmp_path / "tessella-decisions.jsonl").read_text().splitlines()
    assert len(lines) == 2 and "KAN-1" in "".join(lines)
    decisions_file.remove(s, "sig")
    assert len((tmp_path / "tessella-decisions.jsonl").read_text().splitlines()) == 1


def test_ci_reads_the_file_and_local_decisions_stand(tmp_path, real_file):
    """Triage imports decisions from the file once, skips a merge-conflict line, and a second import
    adds nothing."""
    s = _settings(tmp_path)
    decisions_file.save(s, _case(), Decision(action=Action.approve, by="a", at=NOW, board="jira", ticket_key="KAN-1"))
    (tmp_path / "tessella-decisions.jsonl").open("a").write("<<<<<<< a merge conflict\n")
    store = Store(s.storage.path)
    assert decisions_file.load(s, store) == 1 and decisions_file.load(s, store) == 0
    assert store.last_decision("sig").ticket_key == "KAN-1"


def test_a_rejection_the_recheck_undid_is_not_imported_again(tmp_path, real_file):
    """A rejection that was reopened because of new evidence is not brought back by reading the
    decisions file again."""
    s = _settings(tmp_path)
    decisions_file.save(s, _case(), _rejected())
    store = Store(s.storage.path)
    decisions_file.load(s, store)
    store.reopen("sig", store.last_decision("sig"))
    assert store.last_decision("sig") is None
    assert decisions_file.load(s, store) == 0 and store.last_decision("sig") is None


def test_merge_carries_a_reopened_rejection_to_the_laptop(tmp_path):
    """When CI reopened a rejected failure, merging CI's store on the laptop reopens it there too."""
    mine = Store(tmp_path / "mine.sqlite")
    mine.save_case(_case())
    mine.record(_case(), _rejected())
    other = Store(tmp_path / "ci.sqlite")
    other.reopen("sig", _rejected())
    other.db.close()
    mine.merge_from(tmp_path / "ci.sqlite")
    assert mine.last_decision("sig") is None and [c.id for c in mine.open_cases()] == ["c1"]


# -- re-checking rejected failures ---------------------------------------------------------------


JUNIT = """<testsuite tests="1" failures="1"><testcase classname="t" name="test_total">
<failure message="AssertionError: 1 != 2">AssertionError: 1 != 2</failure></testcase></testsuite>"""


@pytest.fixture
def rejected(tmp_path, monkeypatch):
    """A failure rejected as not a bug, and a triage whose evidence and model the test controls."""
    report = tmp_path / "junit.xml"
    report.write_text(JUNIT)
    s = _settings(tmp_path)
    s.inputs.reports = [str(report)]
    monkeypatch.setattr(judging, "warm_models", lambda _: None)
    state = {"verdict": Verdict(category=Category.flaky, confidence=0.9, root_cause="timing"), "calls": 0, "source": "v1"}

    def gather(lead, *a, **k):
        """Stand in for evidence gathering: the test source as the test set it."""
        lead.evidence.append(Evidence(kind=EvidenceKind.test_source, summary="test", excerpt=state["source"]))

    def judge(lead, *a, **k):
        """Stand in for the reader: count the call, remember the evidence and give the set
        verdict."""
        state["calls"] += 1
        state["seen"] = [e.summary for e in lead.evidence]
        return state["verdict"]

    monkeypatch.setattr(evidence, "gather", gather)
    monkeypatch.setattr(judging, "judge", judge)
    first = pipeline.triage(s, rerun=False, use_model=False).cases[0]
    store = Store(s.storage.path)
    first.verdict = Verdict(category=Category.product_bug, confidence=0.8, root_cause="first look")
    first.evidence = [Evidence(kind=EvidenceKind.test_source, summary="test", excerpt="v1")]
    store.save_case(first)
    store.record(first, Decision(action=Action.reject, reason=RejectReason.not_a_bug, by="anna", at=NOW))
    state["calls"] = 0
    return s, store, state, first


def test_nothing_new_means_no_model_call(rejected):
    """A rejected failure that comes back with the same evidence keeps its rejection without asking
    the model."""
    s, store, state, _ = rejected
    result = pipeline.triage(s, rerun=False)
    assert state["calls"] == 0 and result.recalled == 1 and store.last_decision(result.cases[0].signature)


def test_new_evidence_that_changes_the_verdict_reopens_it_with_the_history(rejected):
    """A rejected failure with new evidence is judged again; when the verdict becomes a bug, it
    returns to the queue with a draft and a note saying it was rejected before."""
    s, store, state, first = rejected
    state["source"], state["verdict"] = "v2", Verdict(category=Category.product_bug, confidence=0.9, root_cause="now clear")
    result = pipeline.triage(s, rerun=False)
    assert state["calls"] == 1 and any("rejected as not_a_bug" in x or "rejected as not a bug" in x for x in state["seen"])
    assert store.last_decision(first.signature) is None
    saved = store.open_cases()[0]
    assert saved.draft and "rejected as not a bug" in saved.reopened_from
    row = board.classify(result)[0]
    assert row.status == board.Status.new and "new evidence changed the verdict" in row.note


def test_new_evidence_that_changes_nothing_stands_and_is_not_asked_twice(rejected):
    """When new evidence does not change the verdict, the rejection stands, and the same evidence is
    not sent to the model a second time."""
    s, store, state, first = rejected
    state["source"] = "v2"
    pipeline.triage(s, rerun=False)
    assert state["calls"] == 1 and store.last_decision(first.signature).action == Action.reject
    pipeline.triage(s, rerun=False)
    assert state["calls"] == 1  # the same new evidence is not judged again


def test_a_duplicate_rejection_is_not_rechecked(rejected):
    """A failure rejected as a duplicate is never judged again, whatever evidence comes back."""
    s, store, state, first = rejected
    store.forget(first.signature)
    store.record(first, Decision(action=Action.reject, reason=RejectReason.duplicate, by="a", at=NOW))
    state["source"] = "v2"
    pipeline.triage(s, rerun=False)
    assert state["calls"] == 0


def test_without_a_model_a_rejection_simply_stands(rejected):
    """Without a model, a rejected failure with new evidence keeps its rejection."""
    s, _, state, _ = rejected
    state["source"] = "v2"
    assert pipeline.triage(s, rerun=False, use_model=False).recalled == 1 and state["calls"] == 0


# -- approving offline, and the link from the email ------------------------------------------------


@pytest.fixture
def queue(tmp_path, monkeypatch):
    """A dashboard app filing to Jira, with a client and its form token."""
    s = Settings(board="jira")
    s.storage.path = str(tmp_path / "s.sqlite")
    store = Store(s.storage.path)
    case = _case()
    case.draft = ticket(case)
    store.save_case(case)
    app = create_app(s)
    calls = []
    return TestClient(app), app, store, jira, calls, monkeypatch


def test_approving_offline_records_it_and_files_when_back(queue):
    """Approving while the board is unreachable records a pending approval; opening the page files
    nothing, and housekeeping files it once the board answers."""
    client, app, store, jira, calls, patch = queue

    def down(*a):
        """Stand in for a board that cannot be reached."""
        raise httpx.ConnectError("no network")

    patch.setattr(jira, "create_or_link", down)
    r = client.post("/cases/c1/decide", data={"action": "approve", "csrf": app.state.csrf}, follow_redirects=False)
    assert r.status_code == 303
    d = store.last_decision("sig")
    assert d.action == Action.approve and d.pending and d.ticket_key is None
    app.state.housekeeping.run_once()
    assert "filed when the board can be reached" in client.get("/").text  # still down: stays pending
    patch.setattr(jira, "create_or_link", lambda *a: ("KAN-3", "https://j/KAN-3", False))
    client.get("/")
    assert store.last_decision("sig").pending  # opening the page files nothing
    app.state.housekeeping.run_once()
    d = store.last_decision("sig")
    assert d.ticket_key == "KAN-3" and not d.pending


def test_a_refusal_from_the_board_is_still_an_error(queue):
    """When the board refuses the ticket (not just unreachable), approving fails with an error and
    records nothing."""
    client, app, store, jira, _, patch = queue

    def refuse(*a):
        """Stand in for Jira refusing the project."""
        raise RuntimeError("bad project")

    patch.setattr(jira, "create_or_link", refuse)
    r = client.post("/cases/c1/decide", data={"action": "approve", "csrf": app.state.csrf})
    assert r.status_code == 502 and store.last_decision("sig") is None


def test_a_pending_approval_is_not_reopened_by_triage():
    """A pending approval is waiting to be filed, so triage does not treat it as an approval that
    filed nothing."""
    s = Settings(board="jira")
    s.jira.url, s.jira.project = "https://j", "KAN"
    assert not filed_nothing(s, Decision(action=Action.approve, by="a", at=NOW, pending=True))
    assert filed_nothing(s, Decision(action=Action.approve, by="a", at=NOW))


def test_review_link_opens_a_known_card_and_never_downloads_by_itself(queue, monkeypatch):
    """A review link opens the failure's card when it is already here; for a new run it only shows a
    page with a download button, and never downloads on a GET."""
    client, app, _store, *_ = queue
    r = client.get("/review?case=c1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#case-c1"

    def boom(*a):
        """Fail the test if anything downloads."""
        raise AssertionError("downloaded on a GET")

    monkeypatch.setattr(review, "load", boom)
    page = client.get("/review?run=https://github.com/o/r/actions/runs/9&case=other")
    assert page.status_code == 200 and "github.com" in page.text and "Download and open" in page.text
    assert client.get("/review?run=https://example.com/x").status_code == 400


def test_review_post_needs_the_token_then_loads(queue, monkeypatch):
    """Loading a run from the review page needs the form token; with it, the run is loaded and the
    page opens the failure."""
    client, app, *_ = queue
    loaded = []
    monkeypatch.setattr(review, "load", lambda s, st, run: loaded.append(run))
    data = {"run": "https://github.com/o/r/actions/runs/9", "case": "other"}
    assert client.post("/review", data=data).status_code == 403 and not loaded
    r = client.post("/review", data={**data, "csrf": app.state.csrf}, follow_redirects=False)
    assert r.headers["location"] == "/#case-other" and loaded == [data["run"]]


def _email_rows():
    """A digest with one open failure and one already filed, and the open row."""
    row = {"title": "t", "tests": ["t"], "verdict": "v", "category": "product_bug", "cause": "c", "board": "b",
           "actual": "", "expected": "", "fix": "", "checked_fix": "", "case_id": "c1", "open": True,
           "ticket_key": None, "ticket_url": None}
    filed = {**row, "open": False, "case_id": "c2", "title": "filed", "ticket_key": "KAN-7", "ticket_url": "https://j/KAN-7"}
    return {"headline": "h", "note": None, "counts": {"product_bug": 2}, "rows": [row, filed], "more": 0}, row


def test_email_links_each_failure_to_its_draft_and_never_to_localhost():
    """The email links each failure to its draft on the published page and to its ticket, and never
    to this machine."""
    d, row = _email_rows()
    run, drafts = "https://github.com/o/r/actions/runs/9", "https://github.com/o/r/actions/runs/9/artifacts/5"
    html = ci_email.html_body(d, {}, [], run, drafts)
    assert f'href="{drafts}#case-c1"' in html and html.count(">Open draft</a>") == 1
    assert 'href="https://j/KAN-7"' in html and ">Open KAN-7</a>" in html
    assert "127.0.0.1" not in html and "localhost" not in html and f"tessella review {run}" in html
    text = ci_email.text_body(d, {}, [], run, drafts)
    assert f"Open draft: {drafts}#case-c1" in text and "localhost" not in text and "127.0.0.1" not in text
    assert ci_email.review_url(row, run, None) is None
    assert ci_email.review_url(row, run, "https://tessella.lan:8484/").startswith("https://tessella.lan:8484/review?")


def test_drafts_page_is_complete_escaped_and_has_no_scripts(tmp_path):
    """The drafts page shows every required ticket field for each open failure, escapes the text,
    and has no scripts."""
    store = Store(tmp_path / "s.sqlite")
    case = _case()
    case.verdict.root_cause = "<script>alert(1)</script>"
    case.draft = ticket(case)
    store.save_case(case)
    bare = _case("c9", "s9", verdict=False)
    bare.message = "boom"
    store.save_case(bare)
    filed = _case("c8", "s8")
    store.save_case(filed)
    d = {"headline": "h", "rows": [{"case_id": "c1", "open": True}, {"case_id": "c9", "open": True}, {"case_id": "c8", "open": False}]}
    run = "https://github.com/o/r/actions/runs/9"
    page = drafts.render(d, store, drafts.RunPage(run, {"repo": "o/r"}, [("Allure report", "https://x/a")]))
    assert 'id="case-c1"' in page and 'id="case-c9"' in page and 'id="case-c8"' not in page
    for label in ("Description", "Steps to reproduce", "Actual result", "Expected result", "Environment",
                  "Root cause (suspected)", "Suggested fix"):
        assert label in page
    assert "<script" not in page and "&lt;script&gt;" in page and "boom" in page
    assert f"tessella review {run} --case c1" in page and 'href="https://x/a"' in page


def test_drafts_page_embeds_screenshots(tmp_path):
    """The drafts page embeds a failure's screenshot as a small JPEG and skips a screenshot file
    that is missing."""
    shot = tmp_path / "s.png"
    Image.new("RGB", (2000, 1000), "white").save(shot)
    store = Store(tmp_path / "s.sqlite")
    case = _case()
    case.screenshots = [str(tmp_path / "missing.png"), str(shot)]
    case.draft = ticket(case)
    store.save_case(case)
    page = drafts.render({"headline": "", "rows": [{"case_id": "c1", "open": True}]}, store, drafts.RunPage())
    assert page.count('src="data:image/jpeg;base64,') == 1 and "tessella review --case c1" in page


def test_each_ci_gives_its_run_link():
    """Each supported CI's environment variables give the link to the current run, and each such
    link is recognised for downloading."""
    assert ci_comment.run_url({"TF_BUILD": "True", "SYSTEM_COLLECTIONURI": "https://dev.azure.com/org/",
                               "SYSTEM_TEAMPROJECT": "my proj", "BUILD_BUILDID": "7"}) == \
        "https://dev.azure.com/org/my%20proj/_build/results?buildId=7"
    assert ci_comment.run_url({"JENKINS_URL": "x", "BUILD_URL": "https://j/job/a/1/"}) == "https://j/job/a/1/"
    assert ci_comment.run_url({"CIRCLECI": "true", "CIRCLE_BUILD_URL": "https://c/1"}) == "https://c/1"
    for link in ("https://dev.azure.com/org/my%20proj/_build/results?buildId=7", "https://j.example/job/a/1/",
                 "https://app.circleci.com/pipelines/github/o/r/3/workflows/a/jobs/4",
                 "https://gl.example/g/p/-/pipelines/5", "https://github.com/o/r/actions/runs/9"):
        assert ci_artifacts.host_of(link)


def test_a_test_failing_a_new_way_on_ci_reaches_the_laptop_despite_an_old_decision(tmp_path):
    """When a test that was already decided fails in a new way on CI, the merge brings the new
    failure into the laptop's queue."""
    mine = Store(tmp_path / "mine.sqlite")
    old = _case("slow", "old-failure")
    mine.save_case(old)
    mine.record(old, Decision(action=Action.approve, by="anna", at=NOW))
    mine.db.execute("UPDATE cases SET created_at = '2000-01-01'")
    mine.db.commit()
    db = _database(tmp_path, _case("slow", "new-failure"))
    mine.merge_from(db)
    assert mine.get_case("slow").signature == "new-failure" and [c.id for c in mine.open_cases()] == ["slow"]
    assert mine.merge_from(db) == {k: 0 for k in mine.merge_from(db)}


def test_a_decision_from_a_link_is_confirmed_before_anything_happens(queue):
    """A decision link only shows a confirmation; the decision is recorded by the POST with the form
    token, and an unknown decision is refused."""
    client, app, store, *_ = queue
    page = client.get("/review?case=c1&decide=reject:already_fixed")
    assert page.status_code == 200 and "Mark as already fixed" in page.text and store.last_decision("sig") is None
    assert client.get("/review?case=c1&decide=reject:whatever").status_code == 400
    assert client.get("/review?case=c1&decide=edit", follow_redirects=False).headers["location"] == "/#edit-c1"
    assert client.post("/review", data={"case": "c1", "decide": "reject:already_fixed"}).status_code == 403
    r = client.post("/review", data={"case": "c1", "decide": "reject:already_fixed", "csrf": app.state.csrf},
                    follow_redirects=False)
    assert r.headers["location"] == "/#case-c1"
    d = store.last_decision("sig")
    assert d.action == Action.reject and d.reason == RejectReason.already_fixed
    # once decided, the link only shows it
    assert client.get("/review?case=c1&decide=approve", follow_redirects=False).status_code == 303


def test_a_decision_link_can_load_the_run_first(queue, monkeypatch):
    """A decision link for a failure from a run not loaded yet loads the run on POST and then
    records the decision."""
    client, app, store, *_ = queue
    page = client.get("/review?run=https://github.com/o/r/actions/runs/9&case=new1&decide=reject:flaky")
    assert "Mark as flaky" in page.text and "github.com" in page.text

    def load(settings, st, run):
        """Stand in for loading a CI run: it adds one new failure."""
        st.save_case(_case("new1", "sig-new"))

    monkeypatch.setattr(review, "load", load)
    client.post("/review", data={"run": "https://github.com/o/r/actions/runs/9", "case": "new1",
                                 "decide": "reject:flaky", "csrf": app.state.csrf})
    assert store.last_decision("sig-new").reason == RejectReason.flaky


def test_an_approval_with_no_board_can_be_filed_later_or_taken_back(tmp_path, monkeypatch):
    """An approval made before a board was set up shows as approved, not filed; once a board is set
    up it can be filed, or reopened back into the queue."""
    s = Settings()
    s.storage.path = str(tmp_path / "s.sqlite")
    store = Store(s.storage.path)
    case = _case()
    case.draft = ticket(case)
    store.save_case(case)
    store.record(case, Decision(action=Action.approve, by="a", at=NOW))
    client = TestClient(create_app(s))
    page = client.get("/").text
    assert "Approved, not filed" in page and '"unfiled":true' in page
    app = client.app
    assert client.post("/cases/c1/file", data={"csrf": app.state.csrf}).status_code == 409  # no board yet
    s.board = "jira"
    monkeypatch.setattr(jira, "create_or_link", lambda *a: ("KAN-4", "https://j/KAN-4", False))
    client = TestClient(create_app(s))
    client.post("/cases/c1/file", data={"csrf": client.app.state.csrf})
    assert store.last_decision("sig").ticket_key == "KAN-4"
    client.post("/cases/c1/reopen", data={"csrf": client.app.state.csrf})
    assert store.last_decision("sig") is None and [c.id for c in store.open_cases()] == ["c1"]


def test_each_draft_link_shows_that_draft_alone_with_its_decisions(tmp_path):
    """Opening one draft's link on the drafts page shows only that draft, with links to decide it on
    the team's queue and no scripts."""
    store = Store(tmp_path / "s.sqlite")
    case = _case()
    case.draft = ticket(case)
    store.save_case(case)
    page = drafts.render({"headline": "", "rows": [{"case_id": "c1", "open": True}]}, store,
                         drafts.RunPage("https://github.com/o/r/actions/runs/9", queue_url="https://tessella.lan:8484/"))
    assert "body:has(section:target) section:not(:target)" in page and "<script" not in page
    assert 'href="https://tessella.lan:8484/review?run=https%3A%2F%2Fgithub.com%2Fo%2Fr%2Factions%2Fruns%2F9&amp;case=c1&amp;decide=reject:no_action"' in page
    for label in ("Approve and file", "Flaky test", "Test or setup problem", "No action needed"):
        assert label in page
    assert "Already fixed" not in page and "Environment problem" not in page


def test_draft_buttons_go_to_jira_and_github_when_set_up(tmp_path):
    """With Jira and GitHub set up, Approve opens Jira's prefilled create page with the signature
    label, and other decisions open GitHub's new-file page for one decision file."""
    store = Store(tmp_path / "s.sqlite")
    case = _case()
    case.draft = ticket(case)
    store.save_case(case)
    online = drafts.Online(jira_url="https://acme.atlassian.net", project_id="10000", issue_type_id="10003",
                           github="https://github.com/o/r", branch="main", folder="app/", at="2026-11-15T10:00:00")
    page = drafts.render({"headline": "", "rows": [{"case_id": "c1", "open": True}]}, store, drafts.RunPage(),
                         online=online)
    hrefs = [h.unescape(x) for x in __import__("re").findall(r'href="([^"]+)"', page)]
    jira = next(x for x in hrefs if "CreateIssueDetails" in x)
    q = parse_qs(urlsplit(jira).query)
    assert q["pid"] == ["10000"] and q["issuetype"] == ["10003"] and q["labels"] == ["tessella", "tessella-sig"]
    assert "Root cause (suspected):\nrounding" in q["description"][0] and "*" not in q["description"][0]
    flaky = next(x for x in hrefs if "reason%22%3A+%22flaky" in x or "flaky.json" in x)
    q = parse_qs(urlsplit(flaky).query)
    assert flaky.startswith("https://github.com/o/r/new/main?")
    assert q["filename"] == ["app/tessella-decisions/c1-sig-flaky.json"]
    assert json.loads(q["value"][0]) == {"case_id": "c1", "signature": "sig", "action": "reject", "reason": "flaky",
                                         "at": "2026-11-15T10:00:00"}
    assert not any("127.0.0.1" in x or "localhost" in x for x in hrefs)  # never this machine
    assert "Review and file in Jira" in page and "Edit first" not in page


def test_without_jira_an_approval_is_committed_as_pending_and_nothing_links_here(tmp_path):
    """Without Jira, Approve commits a pending approval file on GitHub; with neither set up, the
    page shows only the command to review locally."""
    store = Store(tmp_path / "s.sqlite")
    case = _case()
    case.draft = ticket(case)
    store.save_case(case)
    rows = {"headline": "", "rows": [{"case_id": "c1", "open": True}]}
    github = drafts.Online(github="https://github.com/o/r", branch="main", at="2026-11-15T10:00:00")
    page = drafts.render(rows, store, drafts.RunPage(), online=github)
    hrefs = [h.unescape(x) for x in __import__("re").findall(r'href="([^"]+)"', page)]
    approve = next(x for x in hrefs if "approve.json" in x)
    assert json.loads(parse_qs(urlsplit(approve).query)["value"][0])["pending"] is True
    assert not any("127.0.0.1" in x for x in hrefs)
    bare = drafts.render(rows, store, drafts.RunPage())
    assert 'class="act"' not in bare and "127.0.0.1" not in bare and "tessella review" in bare


def test_decision_files_committed_on_github_are_read_and_forgotten(tmp_path, real_file):
    """Decision files committed from the drafts page are imported (a broken one is skipped) and
    deleted when the decision is forgotten."""
    s = _settings(tmp_path)
    folder = tmp_path / "tessella-decisions"
    folder.mkdir()
    (folder / "c1-sig-flaky.json").write_text(json.dumps(
        {"case_id": "c1", "signature": "sig", "action": "reject", "reason": "flaky", "at": NOW.isoformat()}))
    (folder / "broken.json").write_text("{")
    store = Store(s.storage.path)
    assert decisions_file.load(s, store) == 1
    assert store.last_decision("sig").reason == RejectReason.flaky
    decisions_file.remove(s, "sig")
    assert not list(folder.glob("c1-*"))


def test_the_dashboard_marks_a_ticket_created_in_jira_as_filed(tmp_path, monkeypatch):
    """A ticket someone created in Jira from the drafts page is found by its label during
    housekeeping and recorded as filed."""
    s = Settings()
    s.storage.path = str(tmp_path / "s.sqlite")
    store = Store(s.storage.path)
    case = _case()
    case.draft = ticket(case)
    store.save_case(case)
    monkeypatch.setattr(housekeeping, "filed_on_board", lambda settings, sig: Decision(
        action=Action.approve, by="", at=NOW, board="jira", ticket_key="KAN-11", ticket_url="https://j/KAN-11"))
    create_app(s).state.housekeeping.run_once()
    assert store.last_decision("sig").ticket_key == "KAN-11" and not store.open_cases()


def test_repo_folder_and_url():
    """On GitHub Actions, the repository link and the project's folder inside the repository are
    read from the environment."""
    env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "o/r", "GITHUB_WORKSPACE": "/w"}
    assert ci_comment.repo_url(env) == "https://github.com/o/r"
    assert ci_comment.repo_folder("/w/examples/demo", env) == "examples/demo/"
    assert ci_comment.repo_folder("/w", env) == "" and ci_comment.repo_folder("/elsewhere", env) == ""


def test_five_buttons_show_the_duplicate_ticket_and_file_a_test_fix(tmp_path):
    """Each draft has five buttons; a possible duplicate is shown with its ticket, and a test
    problem is filed as a labelled test fix."""
    store = Store(tmp_path / "s.sqlite")
    case = _case()
    case.draft = ticket(case)
    case.draft.jira_matches = [{"key": "KAN-7", "summary": "Cancel fails", "url": "https://acme.atlassian.net/browse/KAN-7"}]
    store.save_case(case)
    other = _case("c2", "sig2")
    other.message = "AssertionError: recommendations took 0.86s"
    other.draft = ticket(other)
    store.save_case(other)
    online = drafts.Online(jira_url="https://acme.atlassian.net", project_id="10000", issue_type_id="10003",
                           github="https://github.com/o/r", branch="main", at="2026-11-15T10:00:00")
    page = drafts.render({"headline": "", "rows": [{"case_id": "c1", "open": True}, {"case_id": "c2", "open": True}]},
                         store, drafts.RunPage(), online=online)
    one = page[page.index('id="case-c1"'):page.index('id="case-c2"')]
    assert "Possibly already on the board" in one and 'href="https://acme.atlassian.net/browse/KAN-7"' in one
    assert ">Duplicate of KAN-7<" in one
    two = page[page.index('id="case-c2"'):]
    hrefs = [h.unescape(x) for x in __import__("re").findall(r'href="([^"]+)"', two)]
    search = next(x for x in hrefs if "/issues/?" in x)
    assert 'text ~ "AssertionError recommendations took"' in parse_qs(urlsplit(search).query)["jql"][0]
    fix = next(x for x in hrefs if "tessella-test-fix" in x)
    q = parse_qs(urlsplit(fix).query)
    assert q["summary"][0].startswith("[test fix] ") and "tessella-sig2" in q["labels"]
    assert any("no_action" in x for x in hrefs) and any("flaky" in x for x in hrefs)
    labels = __import__("re").findall(r'rel="noopener">([^<]+)</a>', two)
    assert labels == ["Review and file in Jira", "Search Jira for a duplicate", "Flaky test",
                      "Test or setup problem", "No action needed"]


def test_each_draft_links_to_its_test_in_the_allure_report(tmp_path):
    """Each draft, the Jira description, the email and the PR comment link to the failing test
    inside the Allure report."""
    store = Store(tmp_path / "s.sqlite")
    case = _case()
    case.evidence = [Evidence(kind=EvidenceKind.report, summary="Allure status: failed",
                              ref="reports/allure-report/data/test-cases/abc123.json")]
    case.draft = ticket(case)
    store.save_case(case)
    allure = "https://github.com/o/r/actions/runs/9/artifacts/7"
    online = drafts.Online(jira_url="https://acme.atlassian.net", project_id="1", issue_type_id="2",
                           allure_url=allure)
    page = drafts.render({"headline": "", "rows": [{"case_id": "c1", "open": True}]}, store, drafts.RunPage(),
                         online=online)
    assert f'href="{allure}#testresult/abc123"' in page and "Open this test in the Allure report" in page
    jira = next(h.unescape(x) for x in __import__("re").findall(r'href="([^"]+)"', page) if "CreateIssueDetails" in x)
    assert f"Allure report for this test:\n{allure}#testresult/abc123" in parse_qs(urlsplit(jira).query)["description"][0]
    d = ci_comment.digest([case])
    assert d["rows"][0]["allure_uid"] == "abc123"
    ci_comment.add_allure_links(d, allure)
    assert f'href="{allure}#testresult/abc123"' in ci_email.html_body(d, {}, [], None, None)
    assert f"[Open in Allure]({allure}#testresult/abc123)" in ci_comment.markdown(d)
