"""Logs for diagnosing a run after the fact.

Every `tessella` command writes one JSON-lines file under `.tessella/logs`, holding every
log record of the run at debug level, redacted like everything else Tessella keeps. Only
the newest KEEP files stay. The console shows warnings, or everything with --verbose.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from tessella.safety.redact import redact_text

LOG_DIR = Path(".tessella/logs")
KEEP = 20
_ROOT = "tessella"


class _JsonLines(logging.Formatter):
    """One JSON object per record: when, how serious, where from, what, and any traceback."""

    def format(self, record: logging.LogRecord) -> str:
        """One log record as a redacted JSON line."""
        entry = {"at": datetime.fromtimestamp(record.created).isoformat(timespec="milliseconds"),
                 "level": record.levelname, "logger": record.name,
                 "message": redact_text(record.getMessage())}
        if record.exc_info:
            entry["error"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(entry, ensure_ascii=False)


def start(command: str, folder: Path = LOG_DIR) -> Path:
    """Open this run's log file and return its path."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%d-%H%M%S}-{command or 'tessella'}.jsonl"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(_JsonLines())
    root = logging.getLogger(_ROOT)
    root.setLevel(logging.DEBUG)
    root.addHandler(handler)
    _prune(folder)
    return path


def console(verbose: bool) -> None:
    """Show warnings on stderr, or every record when verbose. Calling it again replaces the
    earlier setting instead of printing every record twice."""
    root = logging.getLogger(_ROOT)
    for old in [h for h in root.handlers if getattr(h, "tessella_console", False)]:
        root.removeHandler(old)
    handler = logging.StreamHandler(sys.stderr)
    handler.tessella_console = True
    handler.setLevel(logging.DEBUG if verbose else logging.WARNING)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root.setLevel(logging.DEBUG)
    root.addHandler(handler)


def _prune(folder: Path) -> None:
    """Delete all but the newest KEEP run logs."""
    for old in sorted(folder.glob("*.jsonl"))[:-KEEP]:
        old.unlink(missing_ok=True)
