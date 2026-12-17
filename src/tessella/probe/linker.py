"""Linker: find values produced by one step and consumed by later steps.

Example: step 2 returns {"id": "ord_8812"}; step 4 calls /orders/ord_8812/cancel.
That becomes variable `order_id` = step2:$.id, so replays use fresh IDs each time.
"""

from __future__ import annotations

import json
import re
from typing import Any

from tessella.models import Flow, Step

_ID_KEY = re.compile(r"(^id$|_id$|Id$|token|ref$|uuid)", re.I)


def _walk(obj: Any, path: str = "$"):
    """Every (JSON path, value) pair in a parsed body, looking at the first 20 items of a list."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:20]):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, obj


def _is_candidate(path: str, value: Any) -> bool:
    """Could this value be an id a later request reuses (an id-like key, a large number, a long
    token)?"""
    if isinstance(value, bool) or value is None:
        return False
    text = str(value)
    key = path.rsplit(".", 1)[-1]
    if _ID_KEY.search(key):
        return len(text) >= 3
    if isinstance(value, int):
        return value >= 1000
    return len(text) >= 8 and " " not in text


def _var_name(path: str, used: set[str]) -> str:
    """A variable name from the last part of a JSON path, made unique among `used`."""
    base = re.sub(r"\[\d+\]", "", path.rsplit(".", 1)[-1]) or "value"
    base = re.sub(r"\W", "_", base).lower()
    name, i = base, 2
    while name in used:
        name, i = f"{base}_{i}", i + 1
    return name


def _uses(step: Step, literal: str) -> bool:
    """Does this step send the literal value, in its URL or its body?"""
    return literal in step.url or literal in json.dumps(step.body, default=str)


def _replace(step: Step, literal: str, placeholder: str) -> None:
    """Put the placeholder where the step sends the literal value."""
    step.url = step.url.replace(literal, placeholder)
    if step.body is not None:
        step.body = json.loads(json.dumps(step.body, default=str).replace(literal, placeholder))


def _link_value(flow: Flow, producer: Step, path: str, value, used: set[str]) -> None:
    """If later steps send this response value, name it as a variable and put {{name}} there."""
    literal = str(value)
    consumers = [step for step in flow.steps[producer.index + 1:] if _uses(step, literal)]
    if not consumers:
        return
    name = _var_name(path, used)
    used.add(name)
    flow.variables[name] = f"step{producer.index}:{path}"
    for step in consumers:
        _replace(step, literal, "{{" + name + "}}")


def link(flow: Flow) -> Flow:
    """Fill flow.variables and replace literal values in later steps with {{name}}."""
    used: set[str] = set()
    candidates = [(producer, path, value) for producer in flow.steps
                  for path, value in _walk(producer.response) if _is_candidate(path, value)]
    for producer, path, value in candidates:
        _link_value(flow, producer, path, value, used)
    return flow
