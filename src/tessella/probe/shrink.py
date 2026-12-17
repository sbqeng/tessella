"""Shrink: reduce a failing flow to the fewest steps that still fail (delta debugging).

`still_fails(steps)` must reset state and replay the given steps; it is supplied by
probe.replay so this module stays pure and easy to test.

PLANNED, not used yet: nothing in Tessella calls this until replay (probe/replay.py) is built.
TODO(probe): wire it in once replay sends requests.
"""

from __future__ import annotations

from typing import Callable, Sequence, TypeVar

T = TypeVar("T")


def _smaller(chunks: list[list[T]], still_fails: Callable[[list[T]], bool]) -> list[T] | None:
    """The first complement (all chunks but one) that still fails, or None when none does."""
    for left_out in range(len(chunks)):
        complement = [item for index, chunk in enumerate(chunks) if index != left_out for item in chunk]
        if complement and still_fails(complement):
            return complement
    return None


def ddmin(items: Sequence[T], still_fails: Callable[[list[T]], bool]) -> list[T]:
    """The smallest part of `items` that still makes `still_fails` true, found by delta debugging:
    try dropping chunks of items, keep any smaller set that still fails, and split into finer
    chunks until no single item can be dropped."""
    current = list(items)
    parts = 2
    while len(current) >= 2:
        size = max(1, len(current) // parts)
        chunks = [current[start:start + size] for start in range(0, len(current), size)]
        smaller = _smaller(chunks, still_fails)
        if smaller is not None:
            current, parts = smaller, max(parts - 1, 2)
        elif parts >= len(current):
            break
        else:
            parts = min(len(current), parts * 2)
    return current
