"""GitHub Issues: issue creation only on SDET approval."""

from __future__ import annotations

from tessella import net
from tessella.config import GitHub
from tessella.models import Draft
from tessella.ports import Filed


def create_issue(cfg: GitHub, draft: Draft, allow: list[str]) -> tuple[str, str]:
    """Create a GitHub issue from an approved draft. Returns (issue key, issue url)."""
    if not (cfg.repo and cfg.token):
        raise RuntimeError("github.repo and the token env var must be set")
    payload = {"title": draft.title, "body": draft.body}
    if cfg.labels:
        payload["labels"] = cfg.labels
    headers = {"Authorization": f"Bearer {cfg.token}", "Accept": "application/vnd.github+json"}
    with net.client(allow, timeout=20, headers=headers) as c:
        r = c.post(f"https://api.github.com/repos/{cfg.repo}/issues", json=payload)
        r.raise_for_status()
        data = r.json()
        return f"#{data['number']}", data["html_url"]


class GitHubBoard:
    """GitHub Issues as a `ports.Board`. It only files: it cannot look tickets up by failure,
    so `can_read` is False and nothing asks it to."""

    name = "github"

    def __init__(self, cfg: GitHub, allow: list[str]):
        self._cfg, self._allow = cfg, allow

    def can_file(self) -> bool:
        return bool(self._cfg.repo)

    def can_read(self) -> bool:
        return False

    def file(self, draft: Draft) -> Filed:
        return Filed(*create_issue(self._cfg, draft, self._allow), linked=False)

    def exists(self, key: str) -> bool:  # noqa: ARG002 - the Board interface; GitHub can't tell
        return True

    def find(self, signature: str) -> Filed | None:  # noqa: ARG002 - the Board interface; GitHub can't tell
        return None
