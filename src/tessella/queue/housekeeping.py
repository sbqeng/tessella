"""Keeping the dashboard's store in step with the board, off the page request.

Opening the dashboard only reads. A background thread, started with the app, checks the
board every few minutes: tickets deleted in Jira drop their decisions, tickets created from
the drafts page are recorded, approvals made while the board was unreachable are filed, and
flaky failures stored without a draft get one. Every step fails open, like triage does.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import httpx

from tessella.safety import egress
from tessella.board.recall import filed_on_board
from tessella.board.recall import ticket_gone
from tessella.config import Settings
from tessella.draft.ticket import ticket
from tessella.memory import decisions_file
from tessella.memory.store import Store
from tessella.models import Case, Category

log = logging.getLogger(__name__)

# How often the board is checked while the dashboard runs.
INTERVAL_S = 120
# Errors that mean the board cannot be reached right now: try again on the next round.
UNREACHABLE = (httpx.TransportError, OSError)
# How many open drafts are looked up on the board per round.
LOOKUPS_PER_ROUND = 25

FileCase = Callable[[Case], tuple[str, str, bool]]


class Housekeeping:
    """Keeps the store in step with the board while the dashboard runs, every INTERVAL_S seconds
    in a background thread."""

    def __init__(self, settings: Settings, store: Store, file_case: FileCase):
        self._settings = settings
        self._store = store
        self._file_case = file_case

    def run_once(self) -> None:
        """One round: drop decisions whose ticket was deleted, record tickets made from the
        drafts page, file pending approvals, draft flaky failures."""
        self._drop_deleted_tickets()
        self._record_tickets_found_by_label()
        self._file_pending_approvals()
        self._draft_flaky_failures()

    def start(self) -> threading.Event:
        """Run now and then every INTERVAL_S seconds; set the returned event to stop."""
        stop = threading.Event()
        threading.Thread(target=self._loop, args=(stop,), name="tessella-housekeeping",
                         daemon=True).start()
        return stop

    def _loop(self, stop: threading.Event) -> None:
        """Run rounds until `stop` is set. A failed round is logged and the next one runs."""
        while True:
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 - one bad round must not end the thread
                log.warning("housekeeping round failed", exc_info=True)
            if stop.wait(INTERVAL_S):
                return

    def _drop_deleted_tickets(self) -> None:
        """A decision whose Jira ticket was deleted goes, so its failure is open again."""
        for case, decision in self._store.recent_decisions():
            if ticket_gone(self._settings, decision):
                self._store.forget(case.signature)
                decisions_file.remove(self._settings, case.signature)

    def _record_tickets_found_by_label(self) -> None:
        """A ticket created in Jira from the drafts page carries the failure's label."""
        drafted = [c for c in self._store.open_cases() if c.draft][:LOOKUPS_PER_ROUND]
        for case in drafted:
            filed = filed_on_board(self._settings, case.signature)
            if filed is not None:
                filed.by = "Jira"
                self._store.record(case, filed)
                decisions_file.save(self._settings, case, filed)

    def _file_pending_approvals(self) -> None:
        """File what was approved while the board could not be reached. Stops at the first
        sign that it still cannot be; the rest waits for the next round."""
        if not self._settings.board or egress.active():
            return
        for case, decision in self._store.pending_filings():
            try:
                key, url, linked = self._file_case(case)
            except UNREACHABLE:
                return
            except Exception:  # noqa: BLE001 - the card keeps saying it is not filed yet
                log.debug("filing a pending approval failed", exc_info=True)
                continue
            decision.ticket_key, decision.ticket_url, decision.linked_existing = key, url, linked
            decision.board, decision.pending = self._settings.board, False
            self._store.mark_filed(case, decision)
            decisions_file.save(self._settings, case, decision)

    def _draft_flaky_failures(self) -> None:
        """Flaky failures stored before they got drafts, or merged from such a store."""
        for case in self._store.open_cases():
            if case.verdict and case.verdict.category == Category.flaky and not case.draft:
                case.draft = ticket(case)
                self._store.save_case(case)
