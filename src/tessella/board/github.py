"""GitHub Issues as the board: a draft becomes an issue only when a reviewer approves it."""

from __future__ import annotations

from tessella.board.port import Filed
from tessella.config import GitHub
from tessella.models import Draft
from tessella.safety import net


def create_issue(github: GitHub, draft: Draft, allow: list[str]) -> tuple[str, str]:
    """Create a GitHub issue from an approved draft. Returns (issue key, issue url)."""
    if not (github.repo and github.token):
        raise RuntimeError("github.repo and the token env var must be set")
    payload = {"title": draft.title, "body": draft.body}
    if github.labels:
        payload["labels"] = github.labels
    headers = {"Authorization": f"Bearer {github.token}", "Accept": "application/vnd.github+json"}
    with net.client(allow, timeout=20, headers=headers) as c:
        r = c.post(f"https://api.github.com/repos/{github.repo}/issues", json=payload)
        r.raise_for_status()
        data = r.json()
        return f"#{data['number']}", data["html_url"]


class GitHubBoard:
    """GitHub Issues as a `ports.Board`. It only files: it cannot look tickets up by failure,
    so `can_read` is False and nothing asks it to."""

    name = "github"

    def __init__(self, github: GitHub, allow: list[str]):
        self._github, self._allow = github, allow

    def can_file(self) -> bool:
        """Is a repository set?"""
        return bool(self._github.repo)

    def can_read(self) -> bool:
        """Never: GitHub issues cannot be looked up by failure."""
        return False

    def file(self, draft: Draft) -> Filed:
        """File the draft as a new issue."""
        return Filed(*create_issue(self._github, draft, self._allow), linked=False)

    def exists(self, key: str) -> bool:  # noqa: ARG002 - the Board interface; GitHub can't tell
        """Always True: GitHub cannot say an issue was deleted, and doubt never re-files."""
        return True

    def find(self, signature: str) -> Filed | None:  # noqa: ARG002 - the Board interface; GitHub can't tell
        """Always None: GitHub issues carry no failure label to search."""
        return None
