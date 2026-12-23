"""Housekeeping runs beside the dashboard, never inside a page request."""

from __future__ import annotations

import time

from tessella.config import Settings
from tessella.memory.store import Store
from tessella.models import Case, Category, Origin, Verdict
from tessella.queue.housekeeping import Housekeeping


def _flaky(store: Store) -> None:
    """Store a flaky failure that has no draft yet."""
    verdict = Verdict(category=Category.flaky, confidence=0.9, root_cause="timing")
    store.save_case(Case(id="f1", origin=Origin.test_failure, title="t", signature="f",
                         verdict=verdict))


def test_start_runs_a_round_at_once_and_stops_when_asked(tmp_path):
    """Housekeeping runs its first round as soon as it starts, and stops when asked."""
    store = Store(tmp_path / "s.sqlite")
    _flaky(store)
    stop = Housekeeping(Settings(), store, file_case=lambda _: ("", "", False)).start()
    deadline = time.monotonic() + 5
    while store.get_case("f1").draft is None and time.monotonic() < deadline:
        time.sleep(0.02)
    stop.set()
    assert store.get_case("f1").draft is not None


def test_without_a_board_nothing_is_filed(tmp_path):
    """Without a board, housekeeping files nothing."""
    store = Store(tmp_path / "s.sqlite")
    filed = []
    Housekeeping(Settings(), store, file_case=filed.append).run_once()
    assert filed == []
