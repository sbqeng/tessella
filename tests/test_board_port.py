"""The board port: the pipeline and dashboard ask "the board", never which one."""

import json

import httpx
import pytest
import respx

from tessella.board import jira
from tessella.board.adapters import board_for
from tessella.board.github import GitHubBoard
from tessella.board.jira import JiraBoard
from tessella.board.port import Filed
from tessella.config import GitHub, Jira, Settings
from tessella.models import Draft, DraftKind

ALLOW = ["x.atlassian.net"]


def test_the_setting_picks_the_adapter():
    """The `board:` setting picks the Jira or GitHub adapter, and none when it is not set."""
    assert board_for(Settings()) is None
    assert board_for(Settings(board="jira")).name == "jira"
    assert board_for(Settings(board="github")).name == "github"


def test_jira_can_be_read_only_with_a_token(monkeypatch):
    """Jira can file with a site and project set, but can be asked about tickets only when its token
    is set too."""
    monkeypatch.delenv("JIRA_TOKEN", raising=False)
    cfg = Jira(url="https://x.atlassian.net", project="KAN", token_env="JIRA_TOKEN")
    assert JiraBoard(cfg, ALLOW).can_file() and not JiraBoard(cfg, ALLOW).can_read()
    monkeypatch.setenv("JIRA_TOKEN", "t")
    assert JiraBoard(cfg, ALLOW).can_read()


def test_jira_finds_a_labelled_ticket_as_a_link(monkeypatch):
    """The Jira adapter returns a ticket found by its label as a link to an existing ticket, and
    nothing when there is none."""
    monkeypatch.setattr(jira, "find_by_signature", lambda *_: ("KAN-7", "https://j/KAN-7"))
    assert JiraBoard(Jira(), ALLOW).find("sig") == Filed("KAN-7", "https://j/KAN-7", linked=True)
    monkeypatch.setattr(jira, "find_by_signature", lambda *_: None)
    assert JiraBoard(Jira(), ALLOW).find("sig") is None


def test_github_only_files():
    """The GitHub adapter can file but cannot be asked about tickets: it never says one is gone and
    never finds one by label."""
    board = GitHubBoard(GitHub(repo="o/r"), [])
    assert board.can_file() and not board.can_read()
    assert board.exists("#1") and board.find("sig") is None


def test_github_files_an_approved_draft_as_an_issue(monkeypatch):
    """Filing on GitHub posts the draft's title, body and the configured labels with the token
    from the named environment variable, and returns the issue number and its page."""
    monkeypatch.setenv("TESSELLA_TEST_GITHUB", "t0ken")
    board = GitHubBoard(GitHub(repo="o/r", token_env="TESSELLA_TEST_GITHUB", labels=["bug"]), ["api.github.com"])
    with respx.mock:
        route = respx.post("https://api.github.com/repos/o/r/issues").mock(
            return_value=httpx.Response(201, json={"number": 7, "html_url": "https://github.com/o/r/issues/7"}))
        filed = board.file(Draft(kind=DraftKind.ticket, title="Cart total wrong", body="steps"))
    sent = route.calls.last.request
    assert (filed.key, filed.url, filed.linked) == ("#7", "https://github.com/o/r/issues/7", False)
    assert json.loads(sent.content) == {"title": "Cart total wrong", "body": "steps", "labels": ["bug"]}
    assert sent.headers["Authorization"] == "Bearer t0ken"


def test_github_refuses_to_file_without_a_token_or_on_an_error(monkeypatch):
    """No token: nothing is sent and the reason is plain. An error answer from GitHub raises, so
    the approval is not recorded as filed."""
    monkeypatch.delenv("TESSELLA_TEST_GITHUB", raising=False)
    draft = Draft(kind=DraftKind.ticket, title="t", body="b")
    with pytest.raises(RuntimeError, match="token"):
        GitHubBoard(GitHub(repo="o/r", token_env="TESSELLA_TEST_GITHUB"), ["api.github.com"]).file(draft)
    monkeypatch.setenv("TESSELLA_TEST_GITHUB", "t0ken")
    with respx.mock, pytest.raises(httpx.HTTPStatusError):
        respx.post("https://api.github.com/repos/o/r/issues").mock(return_value=httpx.Response(422))
        GitHubBoard(GitHub(repo="o/r", token_env="TESSELLA_TEST_GITHUB"), ["api.github.com"]).file(draft)
