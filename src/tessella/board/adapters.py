"""Pick the board adapter the settings name."""

from __future__ import annotations

from tessella.board.github import GitHubBoard
from tessella.board.jira import JiraBoard
from tessella.board.port import Board
from tessella.config import Settings

_ADAPTERS = {"jira": lambda s: JiraBoard(s.jira, s.network.allow),
             "github": lambda s: GitHubBoard(s.github, s.network.allow)}


def board_for(settings: Settings) -> Board | None:
    """The configured board, or None when `board:` is not set."""
    make = _ADAPTERS.get(settings.board or "")
    return make(settings) if make else None
