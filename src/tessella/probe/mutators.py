"""Mutators: what to change in step N. Each yields Mutation objects; replay applies them.

Focus is functional correctness: boundaries, wrong types, identity, step order, parallel sends.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator

from tessella.models import Flow, Step


@dataclass
class Mutation:
    """One change to one step of a flow, to send instead of the recorded request."""

    mutator: str  # e.g. "boundaries.number"
    step: int
    location: str  # "body:quantity", "identity", "order", "concurrency"
    value: Any = None
    description: str = ""


BOUNDARY_NUMBERS = [0, -1, 2**31, 0.0001]
BOUNDARY_STRINGS = ["", " ", "a" * 10_000, "  padded  ", "emoji 🚀", "مرحبا"]


def boundaries(step: Step, limit: int = 8) -> Iterator[Mutation]:
    """Edge values for each body field: zero, negative, huge, empty, padded, other scripts. At
    most `limit`."""
    if not isinstance(step.body, dict):
        return
    edges = [(key, edge) for key, value in step.body.items() for edge in _edges_for(value)]
    for key, edge in edges[:limit]:
        yield Mutation("boundaries", step.index, f"body:{key}", edge, f"{key} = {str(edge)[:20]!r}")


def _edges_for(value) -> list:
    """The edge values to try in place of a field's value: numbers for a number, else text."""
    return BOUNDARY_NUMBERS if isinstance(value, (int, float)) else BOUNDARY_STRINGS


def types(step: Step) -> Iterator[Mutation]:
    """Each body field set to null, and each removed."""
    if not isinstance(step.body, dict):
        return
    for key in step.body:
        yield Mutation("types.null", step.index, f"body:{key}", None, f"{key} = null")
        yield Mutation("types.missing", step.index, f"body:{key}", ..., f"{key} removed")


def identity(step: Step, others: list[str]) -> Iterator[Mutation]:
    """The step sent as each other user."""
    for who in others:
        yield Mutation("identity", step.index, "identity", who, f"step {step.index} as {who}")


def order(step: Step) -> Iterator[Mutation]:
    """The step sent without the one before it, and sent twice."""
    if step.index > 0:
        yield Mutation("order.skip_previous", step.index, "order", step.index - 1,
                       f"skip step {step.index - 1}")
    yield Mutation("order.repeat", step.index, "order", 2, f"send step {step.index} twice")


def concurrency(step: Step, parallel: int = 10) -> Iterator[Mutation]:
    """A step that changes something, sent `parallel` times at once."""
    if step.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        yield Mutation("concurrency", step.index, "concurrency", parallel,
                       f"step {step.index} sent {parallel} times in parallel")


def all_mutations(flow: Flow, enabled: list[str], identities: list[str]) -> Iterator[Mutation]:
    """Every mutation of every step, from the mutators that are turned on."""
    for step in flow.steps:
        if "boundaries" in enabled:
            yield from boundaries(step)
        if "types" in enabled:
            yield from types(step)
        if "identity" in enabled:
            yield from identity(step, identities)
        if "order" in enabled:
            yield from order(step)
        if "concurrency" in enabled:
            yield from concurrency(step)
