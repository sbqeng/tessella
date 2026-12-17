"""Recording a reviewer's decision, and filing the ticket on approval. Plain code: the routes
turn what it returns into HTTP responses."""

from __future__ import annotations

from datetime import datetime

from tessella.board.adapters import board_for
from tessella.board.port import Filed
from tessella.config import Settings
from tessella.memory import decisions_file
from tessella.memory.store import Store
from tessella.models import Action, Case, Decision, RejectReason
from tessella.queue.housekeeping import UNREACHABLE
from tessella.safety import egress
from tessella.safety.fail_open import contained
from tessella.safety.redact_image import for_upload

NO_BOARD = "Set up a board in tessella.yaml first (board: jira, and the jira: section)."


def _not_filed(error: Exception) -> str:
    """Why a ticket was not filed, for the reviewer: nothing is recorded."""
    return f"Not filed: {error}"


class Deciding:
    """What a reviewer can do to a failure: decide it, file an approval that filed nothing,
    or take a decision back."""

    def __init__(self, settings: Settings, store: Store):
        self._settings, self._store = settings, store

    def file(self, case: Case) -> Filed:
        """File a case's draft on the board. Screenshots leave the machine here."""
        return board_for(self._settings).file(for_upload(case.draft, self._settings))

    def record(self, case: Case, action: str, reason: str | None, by: str) -> str | None:
        """Record one decision, filing the ticket on approval. Returns why nothing was
        recorded, or None when it is."""
        decision = Decision(action=Action(action), by=by, at=datetime.now(),
                            reason=RejectReason(reason) if reason else None)
        if decision.action == Action.approve and case.draft and self._settings.board:
            problem = contained(lambda: self._file_now_or_later(case, decision), _not_filed)
            if problem:
                return problem
            decision.board = self._settings.board
        self._store.record(case, decision)
        decisions_file.save(self._settings, case, decision)
        return None

    def _fill_ticket(self, case: Case, decision: Decision) -> None:
        """File the case and put the ticket's key and link on the decision."""
        decision.ticket_key, decision.ticket_url, decision.linked_existing = self.file(case)

    def _file_now_or_later(self, case: Case, decision: Decision) -> None:
        """File the ticket now, or, with no connection to the board (or offline mode), mark the
        decision pending so housekeeping files it later."""
        if egress.active():
            decision.pending = True
            return
        try:
            self._fill_ticket(case, decision)
        except UNREACHABLE:
            decision.pending = True

    def unfiled_approval(self, case: Case | None) -> Decision | None:
        """The approval of this case that filed no ticket, if there is one."""
        past = self._store.last_decision(case.signature) if case else None
        if case is None or not case.draft or not past or past.action != Action.approve or past.ticket_key:
            return None
        return past

    def file_approval(self, case: Case, past: Decision) -> str | None:
        """File an approval that filed nothing because no board was set up then. Returns why
        it was not filed, or None."""
        problem = contained(lambda: self._fill_ticket(case, past), _not_filed)
        if problem:
            return problem
        past.board, past.pending = self._settings.board, False
        self._store.mark_filed(case, past, unfiled_too=True)
        decisions_file.save(self._settings, case, past)
        return None

    def take_back(self, case: Case) -> None:
        """Forget the decision, so the failure waits for a new one."""
        self._store.forget(case.signature)
        decisions_file.remove(self._settings, case.signature)
