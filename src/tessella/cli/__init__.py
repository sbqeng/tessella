"""The `tessella` command. Each module registers its commands on the one Typer app."""

from __future__ import annotations

import sys

from tessella import config, runlog
from tessella.cli import ci, dashboard, evaluation, fix, machine, models, records, triage  # noqa: F401 - registers the commands
from tessella.cli.common import app, console

__all__ = ["app", "main"]


def main() -> None:
    """The `tessella` command: a config problem is one clear message, not a traceback."""
    runlog.start(next((a for a in sys.argv[1:] if not a.startswith("-")), ""))
    try:
        app()
    except config.ConfigError as exc:
        console.print(f"[red]{exc}[/]")
        raise SystemExit(2) from None
