"""Small helpers for the sentences Tessella writes."""

from __future__ import annotations


def plural(count: int, one: str, many: str | None = None) -> str:
    """The count with the right word: "1 failure", "3 failures", or `many` when the plural is
    not just one + "s"."""
    return f"{count} {one if count == 1 else (many or one + 's')}"
