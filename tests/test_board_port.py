"""The board port: the pipeline and dashboard ask "the board", never which one."""

from tessella.config import GitHub, Jira, Settings
from tessella.integrations import jira
from tessella.integrations.boards import board_for
from tessella.integrations.github import GitHubBoard
from tessella.integrations.jira import JiraBoard
from tessella.ports import Filed

ALLOW = ["x.atlassian.net"]


def test_the_setting_picks_the_adapter():
    assert board_for(Settings()) is None
    assert board_for(Settings(board="jira")).name == "jira"
    assert board_for(Settings(board="github")).name == "github"


def test_jira_can_be_read_only_with_a_token(monkeypatch):
    monkeypatch.delenv("JIRA_TOKEN", raising=False)
    cfg = Jira(url="https://x.atlassian.net", project="KAN", token_env="JIRA_TOKEN")
    assert JiraBoard(cfg, ALLOW).can_file() and not JiraBoard(cfg, ALLOW).can_read()
    monkeypatch.setenv("JIRA_TOKEN", "t")
    assert JiraBoard(cfg, ALLOW).can_read()


def test_jira_finds_a_labelled_ticket_as_a_link(monkeypatch):
    monkeypatch.setattr(jira, "find_by_signature", lambda *_: ("KAN-7", "https://j/KAN-7"))
    assert JiraBoard(Jira(), ALLOW).find("sig") == Filed("KAN-7", "https://j/KAN-7", linked=True)
    monkeypatch.setattr(jira, "find_by_signature", lambda *_: None)
    assert JiraBoard(Jira(), ALLOW).find("sig") is None


def test_github_only_files():
    board = GitHubBoard(GitHub(repo="o/r"), [])
    assert board.can_file() and not board.can_read()
    assert board.exists("#1") and board.find("sig") is None
