"""Jira: filing, linking by label, deleted tickets, duplicate search and the board check."""

import json
from datetime import datetime

import httpx
import respx

from tessella import llm
from tessella.board import check as board_check
from tessella.board import jira
from tessella.board.duplicates import jira_duplicates
from tessella.config import Jira, Settings, Storage
from tessella.draft.ticket import ticket
from tessella.memory.store import Store
from tessella.models import Action, Case, Category, Decision, Draft, DraftKind, Origin, Verdict
from tessella.pipeline import _note_duplicates
from tessella.queue.app import create_app

ALLOW = ["x.atlassian.net"]
CFG = Jira(url="https://x.atlassian.net", project="KAN", email="a@b.com")


def _draft(signature="sig123"):
    """A ticket draft for the failure with this signature."""
    return Draft(kind=DraftKind.ticket, title="t", body="b", signature=signature)


@respx.mock
def test_issue_exists_false_only_on_404():
    """A ticket counts as deleted only when Jira answers 404; a server error keeps it, so nothing is
    filed twice on doubt."""
    respx.get("https://x.atlassian.net/rest/api/2/issue/KAN-9").mock(return_value=httpx.Response(404))
    respx.get("https://x.atlassian.net/rest/api/2/issue/KAN-1").mock(
        return_value=httpx.Response(200, json={"key": "KAN-1"}))
    respx.get("https://x.atlassian.net/rest/api/2/issue/KAN-5").mock(return_value=httpx.Response(500))
    assert jira.issue_exists(CFG, "KAN-9", ALLOW) is False
    assert jira.issue_exists(CFG, "KAN-1", ALLOW) is True
    assert jira.issue_exists(CFG, "KAN-5", ALLOW) is True  # 5xx is inconclusive -> keep


@respx.mock
def test_find_by_signature_hit_and_miss():
    """Searching Jira by a failure's signature label finds the ticket when there is one, finds
    nothing when there is none, and does not search without a signature."""
    route = respx.get("https://x.atlassian.net/rest/api/3/search/jql")
    route.mock(return_value=httpx.Response(200, json={"issues": [{"key": "KAN-7"}]}))
    assert jira.find_by_signature(CFG, "sig123", ALLOW) == ("KAN-7", "https://x.atlassian.net/browse/KAN-7")
    route.mock(return_value=httpx.Response(200, json={"issues": []}))
    assert jira.find_by_signature(CFG, "sig123", ALLOW) is None
    assert jira.find_by_signature(CFG, "", ALLOW) is None  # no signature -> no search


@respx.mock
def test_lookups_fail_open_when_jira_cannot_be_reached(monkeypatch):
    """A refused connection or a timeout is not an OSError in httpx; the read-only lookups
    still answer "nothing known" instead of stopping the triage."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    respx.get(url__startswith="https://x.atlassian.net/").mock(side_effect=httpx.ConnectError("down"))
    assert jira.find_by_signature(CFG, "sig123", ALLOW) is None
    assert jira.ticket_status(CFG, "KAN-1", ALLOW) is None
    assert jira.search_text(CFG, ["checkout"], ALLOW) == []
    respx.get(url__startswith="https://x.atlassian.net/").mock(side_effect=httpx.ReadTimeout("slow"))
    assert jira.search_tessella(CFG, ALLOW) == []


@respx.mock
def test_create_issue_links_to_existing_duplicate_instead_of_creating(monkeypatch):
    """Filing a failure that already has a labelled ticket in Jira links to that ticket instead of
    creating a new one."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    respx.get("https://x.atlassian.net/rest/api/3/search/jql").mock(
        return_value=httpx.Response(200, json={"issues": [{"key": "KAN-7"}]}))
    post = respx.post("https://x.atlassian.net/rest/api/2/issue").mock(
        return_value=httpx.Response(201, json={"key": "SHOULD-NOT-HAPPEN"}))
    key, url = jira.create_issue(CFG, _draft(), ALLOW)
    assert key == "KAN-7"
    assert not post.called  # linked to the existing labelled issue; no new issue created


@respx.mock
def test_queue_reconciles_deleted_ticket(tmp_path, monkeypatch):
    """When a filed ticket was deleted in Jira, housekeeping forgets the decision, so the failure
    returns to the queue for approval again."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")

    db = str(tmp_path / "t.sqlite")
    settings = Settings(board="jira", jira=CFG, storage=Storage(path=db),
                        network={"allow": ALLOW})
    seed = Store(db)
    case = Case(id="c1", origin=Origin.test_failure, title="t", message="boom", signature="sig80a1")
    seed.save_case(case)
    seed.record(case, Decision(action=Action.approve, by="sdet", at=datetime(2026, 10, 17),
                               board="jira", ticket_key="KAN-6"))
    assert seed.open_cases() == []  # filed -> hidden

    respx.get("https://x.atlassian.net/rest/api/2/issue/KAN-6").mock(return_value=httpx.Response(404))
    create_app(settings).state.housekeeping.run_once()

    reloaded = Store(db)
    assert reloaded.recent_decisions() == []          # dropped from "Recently decided"
    assert len(reloaded.open_cases()) == 1            # re-surfaced for re-approval


@respx.mock
def test_create_issue_adds_signature_label_when_creating(monkeypatch):
    """A new Jira ticket carries the `tessella` label and the label for its failure's signature."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    respx.get("https://x.atlassian.net/rest/api/3/search/jql").mock(
        return_value=httpx.Response(200, json={"issues": []}))
    post = respx.post("https://x.atlassian.net/rest/api/2/issue").mock(
        return_value=httpx.Response(201, json={"key": "KAN-10"}))
    key, url = jira.create_issue(CFG, _draft("abc"), ALLOW)
    assert key == "KAN-10"
    sent = post.calls.last.request
    labels = json.loads(sent.content)["fields"]["labels"]
    assert "tessella-abc" in labels and "tessella" in labels


@respx.mock
def test_create_or_link_says_whether_a_duplicate_was_avoided(monkeypatch):
    """Filing says whether it linked an existing ticket or created a new one."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    search = respx.get("https://x.atlassian.net/rest/api/3/search/jql")
    post = respx.post("https://x.atlassian.net/rest/api/2/issue").mock(
        return_value=httpx.Response(201, json={"key": "KAN-11"}))
    search.mock(return_value=httpx.Response(200, json={"issues": [{"key": "KAN-7"}]}))
    assert jira.create_or_link(CFG, _draft("abc"), ALLOW)[::2] == ("KAN-7", True)
    assert not post.called
    search.mock(return_value=httpx.Response(200, json={"issues": []}))
    assert jira.create_or_link(CFG, _draft("abc"), ALLOW)[::2] == ("KAN-11", False)
    assert post.called


@respx.mock
def test_ticket_status_reads_status_and_resolution_and_fails_open(monkeypatch):
    """Reading a ticket's status and resolution only reads; a missing ticket, a login page instead
    of JSON, or no token gives nothing."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    route = respx.get("https://x.atlassian.net/rest/api/2/issue/KAN-7")
    route.mock(return_value=httpx.Response(200, json={"fields": {
        "status": {"name": "Done", "statusCategory": {"key": "done"}},
        "resolution": {"name": "Won't Do"},
        "created": "2026-10-01T09:00:00.000+0400", "resolutiondate": "2026-10-03T09:00:00.000+0400"}}))
    got = jira.ticket_status(CFG, "KAN-7", ALLOW)
    assert got == {"status": "Done", "category": "done", "resolution": "Won't Do",
                   "created": "2026-10-01T09:00:00.000+0400", "resolved": "2026-10-03T09:00:00.000+0400"}
    assert route.calls.last.request.method == "GET"  # read-only
    route.mock(return_value=httpx.Response(404))
    assert jira.ticket_status(CFG, "KAN-7", ALLOW) is None
    route.mock(return_value=httpx.Response(200, text="<html>login</html>"))
    assert jira.ticket_status(CFG, "KAN-7", ALLOW) is None
    monkeypatch.delenv("JIRA_TOKEN")
    assert jira.ticket_status(CFG, "KAN-7", ALLOW) is None  # no token: no call at all


def _case_with_draft(title="test_checkout_total[chromium]",
                     message="AssertionError: checkout total ignores discount code"):

    """A judged product bug with its ticket draft."""
    case = Case(id="c9", origin=Origin.test_failure, title=title, message=message, signature="s9")
    case.verdict = Verdict(category=Category.product_bug, confidence=0.9,
                           root_cause="discount is not applied to the checkout total")
    case.draft = ticket(case)
    return case


def _search_reply(*issues):
    """Jira's search answer listing these (key, summary) issues."""
    return httpx.Response(200, json={"issues": [
        {"key": k, "fields": {"summary": s, "status": {"name": "To Do"}}} for k, s in issues]})


@respx.mock
def test_search_text_queries_plain_words_and_fails_open(monkeypatch):
    """Text search sends only plain words, so a quote cannot break the query, and gives nothing on a
    server error, with no words or with no token."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    route = respx.get("https://x.atlassian.net/rest/api/3/search/jql")
    route.mock(return_value=_search_reply(("KAN-3", "Discount code ignored at checkout")))
    found = jira.search_text(CFG, ["discount", "checkout", 'bad"word'], ALLOW)
    assert found == [{"key": "KAN-3", "summary": "Discount code ignored at checkout",
                      "status": "To Do", "url": "https://x.atlassian.net/browse/KAN-3"}]
    jql = route.calls.last.request.url.params["jql"]
    assert 'text ~ "discount OR checkout"' in jql and "bad" not in jql  # never a broken quote
    route.mock(return_value=httpx.Response(500))
    assert jira.search_text(CFG, ["discount"], ALLOW) == []
    assert jira.search_text(CFG, [], ALLOW) == []  # nothing to search for -> no call
    monkeypatch.delenv("JIRA_TOKEN")
    assert jira.search_text(CFG, ["discount"], ALLOW) == []


@respx.mock
def test_jira_duplicates_lists_near_matches_only(monkeypatch):
    """Duplicate search lists only tickets that read like the draft, and does not search when Jira
    is not the board or the search is turned off."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    respx.get("https://x.atlassian.net/rest/api/3/search/jql").mock(return_value=_search_reply(
        ("KAN-3", "Discount code ignored at checkout"),
        ("KAN-4", "Checkout page slow"),          # one shared word: not a duplicate
        ("KAN-5", "Login button misaligned")))
    settings = Settings(board="jira", jira=CFG, network={"allow": ALLOW})
    found = jira_duplicates(_case_with_draft(), settings, use_model=False)
    assert [i["key"] for i in found] == ["KAN-3"]
    # Not the board, or switched off: no search at all.
    assert jira_duplicates(_case_with_draft(), Settings(jira=CFG, network={"allow": ALLOW})) == []
    off = Settings(board="jira", jira=CFG.model_copy(update={"search_duplicates": False}),
                   network={"allow": ALLOW})
    assert jira_duplicates(_case_with_draft(), off) == []


@respx.mock
def test_jira_duplicates_scores_with_the_embedder_when_configured(monkeypatch, tmp_path):
    """With an embedder configured, duplicate search ranks tickets by meaning, so a ticket worded
    differently can still match."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    respx.get("https://x.atlassian.net/rest/api/3/search/jql").mock(return_value=_search_reply(
        ("KAN-3", "Promo codes do nothing"), ("KAN-5", "Login button misaligned")))
    # The failure and KAN-3 point the same way; KAN-5 does not.
    monkeypatch.setattr(llm, "_embed_texts", lambda ms, texts, allow: [[1, 0], [0.95, 0.05], [0, 1]])
    settings = Settings(board="jira", jira=CFG, network={"allow": [*ALLOW, "localhost:11435"]},
                        models={"embedder": {"name": "nomic-embed-text"}})
    settings.data_policy.audit_log = str(tmp_path / "calls.jsonl")  # not the repository's own log
    found = jira_duplicates(_case_with_draft(), settings)
    assert [i["key"] for i in found] == ["KAN-3"]


def test_note_duplicates_adds_keys_and_body_lines():
    """Possible duplicates are added to the draft's list and to its body."""
    draft = _case_with_draft().draft
    _note_duplicates(draft, [{"key": "KAN-3", "summary": "Discount ignored", "status": "To Do"}])
    assert draft.possible_duplicates == ["KAN-3"]
    assert "Possible duplicates already in Jira:**\n- KAN-3 (To Do): Discount ignored" in draft.body


@respx.mock
def test_board_check_reads_only_and_names_the_problem(monkeypatch, tmp_path):
    """The board check names a missing token, then checks sign-in, project and issue type with reads
    only, and files nothing."""
    settings = Settings(board="jira", jira=CFG, network={"allow": ALLOW},
                        storage={"path": str(tmp_path / "t.sqlite")})
    assert board_check.check(settings)[0].message == "the env var JIRA_TOKEN is not set"
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    respx.get("https://x.atlassian.net/rest/api/2/myself").mock(
        return_value=httpx.Response(200, json={"displayName": "Anna"}))
    respx.get("https://x.atlassian.net/rest/api/2/project/KAN").mock(
        return_value=httpx.Response(200, json={"issueTypes": [{"name": "Task"}]}))
    respx.get("https://x.atlassian.net/rest/api/3/search/jql").mock(return_value=_search_reply())
    post = respx.post(url__regex=r".*").mock(return_value=httpx.Response(201))
    checks = {c.name: c for c in board_check.check(settings)}
    assert checks["sign-in"].ok and "Anna" in checks["sign-in"].message
    assert checks["issue type"].ok is False and "Task" in checks["issue type"].message
    assert not post.called  # files nothing


@respx.mock
def test_board_check_verifies_link_back_and_duplicate_search_per_filed_ticket(monkeypatch, tmp_path):
    """For each filed ticket, the board check confirms the label finds it again and duplicate search
    would list it."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    db = str(tmp_path / "t.sqlite")
    store = Store(db)
    case = _case_with_draft()
    store.save_case(case)
    store.record(case, Decision(action=Action.approve, by="sdet", at=datetime(2026, 10, 18),
                                board="jira", ticket_key="KAN-9"))
    filed = {"key": "KAN-9", "fields": {"summary": case.draft.title, "status": {"name": "To Do"}}}

    def reply(request):
        """Stand in for Jira's search: the label search finds the filed ticket, text search finds
        nothing."""
        jql = request.url.params["jql"]
        if f"tessella-{case.signature}" in jql or 'labels = "tessella"' in jql:
            return httpx.Response(200, json={"issues": [filed]})
        return httpx.Response(200, json={"issues": []})  # Jira's text index found nothing

    respx.get("https://x.atlassian.net/rest/api/3/search/jql").mock(side_effect=reply)
    settings = Settings(board="jira", jira=CFG, network={"allow": ALLOW}, storage={"path": db})
    checks = {c.name: c for c in board_check.filed(settings)}
    assert checks["KAN-9 link-back"].ok
    assert checks["KAN-9 duplicate search"].ok  # found through the tessella label


def test_a_filed_body_is_jira_wiki_markup_not_markdown():
    """The Markdown body is turned into Jira wiki markup (bold, code, lists), and code blocks are
    left as they are."""
    body = ("**Description:** it broke at `cancel`\n\n**Steps to reproduce:**\n1. Pay\n2. Cancel\n\n"
            "- a note\n```diff\n**not bold** in code\n1. not a list\n```\n_Drafted by Tessella._")
    assert jira.wiki(body).splitlines() == [
        "*Description:* it broke at {{cancel}}", "", "*Steps to reproduce:*", "# Pay", "# Cancel", "",
        "* a note", "{code}", "**not bold** in code", "1. not a list", "{code}", "_Drafted by Tessella._"]


@respx.mock
def test_create_issue_sends_wiki_markup(monkeypatch):
    """Filing sends the body to Jira as wiki markup."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    respx.get("https://x.atlassian.net/rest/api/3/search/jql").mock(return_value=httpx.Response(200, json={"issues": []}))
    post = respx.post("https://x.atlassian.net/rest/api/2/issue").mock(
        return_value=httpx.Response(201, json={"key": "KAN-1"}))
    draft = Draft(kind=DraftKind.ticket, title="t", body="**Root cause:** x", signature="s")
    jira.create_issue(CFG, draft, ALLOW)
    assert json.loads(post.calls.last.request.content)["fields"]["description"] == "*Root cause:* x"


@respx.mock
def test_a_failed_screenshot_upload_keeps_the_created_issue(monkeypatch, tmp_path):
    """The issue is already created when screenshots are uploaded, so a refused or unreachable
    upload is skipped and filing still returns the new ticket."""
    monkeypatch.setenv("JIRA_TOKEN", "faketoken")
    shots = [tmp_path / "a.png", tmp_path / "b.png"]
    for shot in shots:
        shot.write_bytes(b"png")
    respx.get("https://x.atlassian.net/rest/api/3/search/jql").mock(return_value=httpx.Response(200, json={"issues": []}))
    respx.post("https://x.atlassian.net/rest/api/2/issue").mock(return_value=httpx.Response(201, json={"key": "KAN-12"}))
    upload = respx.post("https://x.atlassian.net/rest/api/2/issue/KAN-12/attachments").mock(
        side_effect=[httpx.ConnectError("down"), httpx.Response(413)])
    draft = Draft(kind=DraftKind.ticket, title="t", body="b", signature="s", images=[str(p) for p in shots])
    assert jira.create_or_link(CFG, draft, ALLOW)[0] == "KAN-12"
    assert upload.call_count == 2


def test_board_check_for_github_names_each_problem(monkeypatch):
    """`doctor --board` on GitHub says what is missing (repo, token, allowlist), whether the
    repository answers, and whether issues are turned off, reading only."""
    monkeypatch.delenv("TESSELLA_TEST_GITHUB", raising=False)
    settings = Settings(board="github")
    settings.github.token_env = "TESSELLA_TEST_GITHUB"
    assert board_check.check(settings)[0].name == "config"
    settings.github.repo = "o/r"
    assert board_check.check(settings)[0].name == "token"
    monkeypatch.setenv("TESSELLA_TEST_GITHUB", "t0ken")
    assert board_check.check(settings)[0].name == "network"
    settings.network.allow = ["api.github.com"]
    with respx.mock:
        repo = respx.get("https://api.github.com/repos/o/r")
        repo.mock(return_value=httpx.Response(404))
        assert board_check.check(settings)[0].message == "GitHub answered 404 for o/r"
        repo.mock(side_effect=httpx.ConnectError("down"))
        assert board_check.check(settings)[0].name == "connection"
        repo.mock(return_value=httpx.Response(200, json={"full_name": "o/r", "has_issues": False}))
        checks = {c.name: c.ok for c in board_check.check(settings)}
    assert checks == {"repo": True, "issues": False, "permission": None}
    assert all(request.method == "GET" for request, _ in respx.calls)
    assert board_check.check(Settings())[0].message == "set board: jira or board: github"
