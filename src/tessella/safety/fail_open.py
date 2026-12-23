"""Steps that must never stop a run.

Some work is nice to have: run history, duplicate search, a log server, a board check, a
screenshot description. When such a step fails, Tessella carries on without its result
instead of failing the triage or the CI build ("fail open"). This module is the one place
that catches every error for that, so feature code stays free of catch-all try blocks and
every such failure is logged the same way. `noting_failure` is its one exception to failing
open: it lets a record of the failure be written (a progress line, an eval log) and then raises
the error unchanged.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TypeVar

log = logging.getLogger(__name__)

Result = TypeVar("Result")


def quietly(step: str, action: Callable[[], Result], fallback: Result) -> Result:
    """The result of `action()`, or `fallback` if it raises anything. The error is logged
    (with its traceback, at debug level) under the name of the `step` that failed."""
    try:
        return action()
    except Exception:  # the one catch-all: see the module docstring
        log.debug("%s failed; carrying on without it", step, exc_info=True)
        return fallback


def contained(action: Callable[[], Result], when_failed: Callable[[Exception], Result]) -> Result:
    """The result of `action()`, or `when_failed(error)` if it raises anything: for one
    failure among many (a cluster, a CI step) whose error becomes part of the result."""
    try:
        return action()
    except Exception as error:  # the one catch-all: see the module docstring
        return when_failed(error)


@contextmanager
def noting_failure(note: Callable[[Exception], None]) -> Iterator[None]:
    """Run the block; if it raises anything, pass the error to `note` and raise it again. For a
    record of what failed that must not change what fails."""
    try:
        yield
    except Exception as error:  # the one catch-all: see the module docstring
        note(error)
        raise
