"""Oracles: decide whether a mutated replay shows a bug.

Each oracle compares the mutated result with the baseline (the unmutated replay).

PLANNED, not used yet: nothing in Tessella calls this until replay (probe/replay.py) is built.
TODO(probe): wire it in once replay sends requests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tessella.probe.mutators import Mutation


@dataclass
class Result:
    """What one changed request did, next to what the unchanged request did (the baseline)."""

    mutation: Mutation
    status: int
    body: Any
    baseline_status: int
    baseline_body: Any
    state_before: Any = None  # read-back of the resource before the step
    state_after: Any = None  # read-back after the step
    created_count: int | None = None  # for duplicate checks


@dataclass
class Finding:
    """A bug an oracle sees in a Result: which oracle, how severe, and a one-line title."""

    oracle: str
    severity: str
    title: str
    result: Result


def server_error(result: Result) -> Finding | None:
    """The server failed (5xx) on a changed request."""
    if result.status >= 500:
        return Finding("server_error", "high", f"{result.status} on {result.mutation.description}", result)
    return None


def accepted_invalid(result: Result) -> Finding | None:
    """A request with a missing, null, negative or empty value was accepted (2xx)."""
    invalid = result.mutation.mutator.startswith(("types", "boundaries"))
    if invalid and 200 <= result.status < 300 and result.mutation.value in (None, ..., -1, ""):
        return Finding("accepted_invalid", "medium",
                       f"Invalid input accepted: {result.mutation.description}", result)
    return None


def rejected_but_changed(result: Result) -> Finding | None:
    """The request was refused (4xx) but the resource changed anyway."""
    if 400 <= result.status < 500 and result.state_before is not None and result.state_before != result.state_after:
        return Finding("state_check", "critical",
                       f"Request rejected but state changed: {result.mutation.description}", result)
    return None


def other_user_access(result: Result) -> Finding | None:
    """Another user got the same data back as the user who owns it."""
    if result.mutation.mutator == "identity" and 200 <= result.status < 300 and result.body == result.baseline_body:
        return Finding("authz", "critical",
                       f"{result.mutation.value} received user A's data: {result.mutation.description}", result)
    return None


def duplicate_effect(result: Result) -> Finding | None:
    """Sending a request twice, or in parallel, created more than one thing."""
    repeated = result.mutation.mutator in ("concurrency", "order.repeat")
    if repeated and result.created_count is not None and result.created_count > 1:
        return Finding("duplicate_effect", "critical",
                       f"{result.created_count} effects from {result.mutation.description}", result)
    return None


ORACLES = [server_error, accepted_invalid, rejected_but_changed, other_user_access,
           duplicate_effect]


def judge(result: Result) -> list[Finding]:
    """Every finding the oracles see in this result."""
    return [finding for finding in (oracle(result) for oracle in ORACLES) if finding]
