"""Plain-text formatting shared by the report's data and its HTML: escaping, counts, times."""

from __future__ import annotations

from datetime import datetime
from html import escape


def escape_html(value: object) -> str:
    """The value as text that is safe inside HTML (None becomes empty)."""
    return escape("" if value is None else str(value), quote=True)


def hours(minutes: float) -> str:
    """'45 min' or '2.3 hours'; a loss keeps its minus sign."""
    sign = "\u2212" if minutes < -0.5 else ""
    m = abs(minutes)
    return f"{sign}{m:.0f} min" if m < 60 else f"{sign}{m / 60:.1f} hours"


def minutes_number(minutes: float) -> str:
    """Minutes as a short number: whole from 10, one decimal below, with a real minus sign."""
    sign = "\u2212" if minutes < -0.05 else ""
    size = abs(minutes)
    return f"{sign}{size:.0f}" if size >= 10 else f"{sign}{size:.1f}"


def readable_time(iso: str | None) -> str:
    """An ISO time as "12 Dec 2026, 08:30" in local time, or "never" when there is none."""
    if not iso:
        return "never"
    try:
        moment = datetime.fromisoformat(iso)
        if moment.tzinfo:  # the audit log is written in UTC; show it in local time like the rest
            moment = moment.astimezone().replace(tzinfo=None)
        return moment.strftime("%d %b %Y, %H:%M")
    except ValueError:
        return str(iso)


def safe_url(url: str | None) -> str | None:
    """The URL if it is http or https, else None, so a link can never run script."""
    return url if url and url.lower().startswith(("http://", "https://")) else None
