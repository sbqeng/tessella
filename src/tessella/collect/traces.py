"""Playwright trace.zip reader: the network log of a test becomes a Flow.

This is what lets probe work without anyone recording a HAR by hand:
the team's own test suite already records every request it makes.

Request and response bodies are not inline in the network log: each names a file under
resources/ (`_file` in current Playwright, `_sha1` in older versions), read from the zip.
"""

from __future__ import annotations

import contextlib
import json
import zipfile
from pathlib import Path

from tessella.collect.har import entries_to_steps
from tessella.models import Flow


def _resource(z: zipfile.ZipFile, holder: dict | None) -> None:
    """Inline the body a HAR-like entry keeps in the zip's resources/ folder."""
    if not holder or holder.get("text"):
        return
    name = holder.get("_file") or (f"resources/{holder['_sha1']}" if holder.get("_sha1") else None)
    if not name:
        return
    with contextlib.suppress(KeyError):  # a body the trace did not keep stays empty
        holder["text"] = z.read(name).decode(errors="ignore")


def _event(line: str) -> dict | None:
    """One JSON line of the network log, or None when it cannot be read."""
    try:
        return json.loads(line)
    except ValueError:
        return None


def _network_entries(z: zipfile.ZipFile, name: str) -> list[dict]:
    """The requests in one network log of the trace, HAR-like, with their bodies inlined."""
    entries = []
    for line in z.read(name).decode(errors="ignore").splitlines():
        event = _event(line)
        if not event or event.get("type") != "resource-snapshot" or "snapshot" not in event:
            continue
        entry = event["snapshot"]
        _resource(z, (entry.get("request") or {}).get("postData"))
        _resource(z, (entry.get("response") or {}).get("content"))
        entries.append(entry)
    return entries


class TraceReader:
    """Reads a Playwright trace.zip into a Flow: the requests the test made."""

    name = "playwright_trace"

    def can_read(self, path: Path) -> bool:
        """Is this a Playwright trace.zip?"""
        return path.is_file() and path.name.endswith("trace.zip")

    def read(self, path: Path, redact_keys: list[str]) -> list[Flow]:
        """The trace as one Flow, with the values of `redact_keys` masked."""
        with zipfile.ZipFile(path) as z:
            entries = [entry for name in z.namelist() if name.endswith(".network")
                       for entry in _network_entries(z, name)]
        return [Flow(name=path.parent.name, steps=entries_to_steps(entries, redact_keys))]


READER = TraceReader()
