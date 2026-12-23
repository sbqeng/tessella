"""What the board says about decisions made earlier: a ticket deleted since, a ticket filed
from another machine, an approval that filed nothing because no board was set up then.
Every question fails open: on any doubt the earlier decision stands."""

from __future__ import annotations

from datetime import datetime

from tessella.board.adapters import board_for
from tessella.board.port import Board
from tessella.config import Settings
from tessella.models import Action, Decision
from tessella.safety import egress
from tessella.safety.fail_open import quietly


def can_ask_board(board: Board | None) -> bool:
    """Can the board be asked about tickets now: set up for reading, and not in offline mode?"""
    return bool(board and board.can_read()) and not egress.active()


def ticket_gone(settings: Settings, past: Decision) -> bool:
    """True only when a ticket filed earlier on this board is confirmed deleted. Fails open:
    another board, a board that can't be asked, or one that can't be reached returns False, so
    triage keeps the existing recall and never re-files on doubt (offline/CI stay unaffected)."""
    board = board_for(settings)
    if not (board and past.ticket_key and past.board == board.name and board.can_read()):
        return False
    # Any doubt (no answer, an error) means the ticket stands: never re-file on doubt.
    return quietly("asking the board about a ticket", lambda: not board.exists(past.ticket_key), False)


def filed_on_board(settings: Settings, signature: str) -> Decision | None:
    """The ticket already on the board for this failure, for a machine with no memory of
    filing it (a CI runner). Only `tessella ci` asks: on a laptop the store knows, and
    `tessella forget` must be able to bring a failure back. Fails open."""
    board = board_for(settings)
    if not can_ask_board(board):
        return None
    found = quietly("searching the board for a failure", lambda: board.find(signature), None)
    if not found:
        return None
    return Decision(action=Action.approve, by="", at=datetime.now(), board=board.name,
                    ticket_key=found.key, ticket_url=found.url, linked_existing=True)


def filed_nothing(settings: Settings, past: Decision) -> bool:
    """An approval that filed no ticket because no board was set up then, now that one is.
    That decision never reached anyone, so the failure is judged again and goes back to the
    queue. Approvals with a ticket and rejections stand."""
    if past.action != Action.approve or past.ticket_key or past.pending:
        return False
    board = board_for(settings)
    return bool(board and board.can_file())
