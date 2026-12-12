"""Plain-text formatting shared by the report's data and its HTML: escaping, counts, times."""

from __future__ import annotations

from datetime import datetime
from html import escape


def esc(value: object) -> str:
    return escape("" if value is None else str(value), quote=True)


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def hours(minutes: float) -> str:
    """'45 min' or '2.3 hours'; a loss keeps its minus sign."""
    sign = "\u2212" if minutes < -0.5 else ""
    m = abs(minutes)
    return f"{sign}{m:.0f} min" if m < 60 else f"{sign}{m / 60:.1f} hours"


def mins(minutes: float) -> str:
    sign = "\u2212" if minutes < -0.05 else ""
    m = abs(minutes)
    return f"{sign}{m:.0f}" if m >= 10 else f"{sign}{m:.1f}"


def when(iso: str | None) -> str:
    if not iso:
        return "never"
    try:
        when = datetime.fromisoformat(iso)
        if when.tzinfo:  # the audit log is written in UTC; show it in local time like the rest
            when = when.astimezone().replace(tzinfo=None)
        return when.strftime("%d %b %Y, %H:%M")
    except ValueError:
        return str(iso)


def safe_url(url: str | None) -> str | None:
    return url if url and url.lower().startswith(("http://", "https://")) else None
