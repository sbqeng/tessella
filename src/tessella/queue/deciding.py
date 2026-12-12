"""Recording a reviewer's decision, and filing the ticket on approval. Plain code: the routes
turn what it returns into HTTP responses."""

from __future__ import annotations

from datetime import datetime

import httpx

from tessella.safety import egress
from tessella.config import Settings
from tessella.board.adapters import board_for
from tessella.memory import decisions_file
from tessella.memory.store import Store
from tessella.models import Action, Case, Decision, RejectReason
from tessella.board.port import Filed
from tessella.queue.housekeeping import UNREACHABLE
from tessella.safety.redact_image import for_upload

NO_BOARD = "Set up a board in tessella.yaml first (board: jira, and the jira: section)."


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
            try:
                if egress.active():
                    raise httpx.ConnectError("offline mode")
                decision.ticket_key, decision.ticket_url, decision.linked_existing = self.file(case)
            except UNREACHABLE:  # no internet: the decision stands and is filed later
                decision.pending = True
            except Exception as exc:  # noqa: BLE001 - say why, and record nothing
                return f"Not filed: {exc}"
            decision.board = self._settings.board
        self._store.record(case, decision)
        decisions_file.save(self._settings, case, decision)
        return None

    def unfiled_approval(self, case: Case | None) -> Decision | None:
        """The approval of this case that filed no ticket, if there is one."""
        past = self._store.last_decision(case.signature) if case else None
        if case is None or not case.draft or not past or past.action != Action.approve or past.ticket_key:
            return None
        return past

    def file_approval(self, case: Case, past: Decision) -> str | None:
        """File an approval that filed nothing because no board was set up then. Returns why
        it was not filed, or None."""
        try:
            past.ticket_key, past.ticket_url, past.linked_existing = self.file(case)
        except Exception as exc:  # noqa: BLE001 - say why; the approval stays as it was
            return f"Not filed: {exc}"
        past.board, past.pending = self._settings.board, False
        self._store.mark_filed(case, past, unfiled_too=True)
        decisions_file.save(self._settings, case, past)
        return None

    def take_back(self, case: Case) -> None:
        """Forget the decision, so the failure waits for a new one."""
        self._store.forget(case.signature)
        decisions_file.remove(self._settings, case.signature)
