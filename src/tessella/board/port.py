"""The interface the core files tickets through. `board/jira.py` and `board/github.py`
implement it, so the pipeline and the dashboard ask "the board", never which board it is."""

from __future__ import annotations

from typing import NamedTuple, Protocol

from tessella.models import Draft


class Filed(NamedTuple):
    """Where an approved draft ended up. `linked` is True when an existing ticket for the same
    failure was found and linked instead of filing a duplicate."""

    key: str
    url: str
    linked: bool


class Board(Protocol):
    """An issue tracker that approved drafts are filed on."""

    name: str  # the `board:` setting this adapter answers to, e.g. "jira"

    def can_file(self) -> bool:
        """Is it set up enough to say where a ticket would go?"""

    def can_read(self) -> bool:
        """Can it be asked about tickets already on it (it has a token and a project)?"""

    def file(self, draft: Draft) -> Filed:
        """File the draft, or link the ticket already filed for its failure."""

    def exists(self, key: str) -> bool:
        """False only when the ticket is known to be deleted; any doubt says True."""

    def find(self, signature: str) -> Filed | None:
        """The ticket already filed for this failure, if the board can tell."""
