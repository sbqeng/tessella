"""The board port: the pipeline and dashboard ask "the board", never which one."""

from tessella.board import jira
from tessella.board.adapters import board_for
from tessella.board.github import GitHubBoard
from tessella.board.jira import JiraBoard
from tessella.board.port import Filed
from tessella.config import GitHub, Jira, Settings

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
