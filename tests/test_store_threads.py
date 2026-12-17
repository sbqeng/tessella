"""The store gives each thread its own connection: reads don't queue behind one lock."""

from __future__ import annotations

import threading

from tessella.memory.store import Store
from tessella.models import Case, Origin


def _case() -> Case:
    """A failure to save."""
    return Case(id="c1", origin=Origin.test_failure, title="t", message="boom", signature="sig1")


def _in_thread(fn):
    """The result of `fn` called on another thread."""
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("value", fn()))
    t.start()
    t.join()
    return out["value"]


def test_each_thread_has_its_own_connection(tmp_path):
    """Each thread gets its own database connection."""
    store = Store(tmp_path / "t.sqlite")
    assert _in_thread(lambda: store.db) is not store.db


def test_a_write_in_one_thread_is_read_in_another(tmp_path):
    """What one thread saves, another thread can read."""
    store = Store(tmp_path / "t.sqlite")
    store.save_case(_case())
    assert _in_thread(lambda: store.get_case("c1")) is not None


def test_a_read_does_not_wait_for_a_writer_holding_the_lock(tmp_path):
    """Reading does not wait while another thread holds the write lock."""
    store = Store(tmp_path / "t.sqlite")
    store.save_case(_case())
    with store._lock:  # a write in progress elsewhere
        assert _in_thread(lambda: store.get_case("c1")) is not None


def test_an_in_memory_store_shares_one_connection():
    """An in-memory store has one connection for all threads, since each new connection would be an
    empty database."""
    store = Store(":memory:")
    store.save_case(_case())
    assert _in_thread(lambda: store.db) is store.db
    assert _in_thread(lambda: store.get_case("c1")) is not None
