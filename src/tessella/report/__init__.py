"""`tessella report`: one self-contained HTML page built from Tessella's own local data.

Reads the case store (cases, decisions, run history) and the model audit log. Nothing is
fetched, nothing is sent: the page has no external scripts, fonts or images, so it can be
attached to a CI run, mailed, or opened from a file share.

`build` turns the store into a plain dict (easy to test, easy to dump as JSON later);
`render` turns that dict into HTML. Every number on the page comes from the dict, and the
page says how it was computed. The one estimate (hours saved) is built from assumptions the
reader can edit, and is labelled as an estimate.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from tessella.config import Settings
from tessella.memory.store import Store
from tessella.report import cases, panels
from tessella.report.data import build
from tessella.report.panels import PANELS, TABS, panel
from tessella.report.saved import time_saved
from tessella.report.text import escape_html, readable_time

__all__ = ["PANELS", "SUMMARY_PANELS", "TABS", "VIEWS", "LivePage", "build", "render", "write"]

TEMPLATE = Path(__file__).parent / "template.html"
VIEWS = ("full", "management")


# What the short page keeps. The rest is detail a manager does not need to open.
SUMMARY_PANELS = ("saved", "outcomes", "funnel", "trust", "runs", "models")


def _tabs(shown: list[tuple[str, str]]) -> str:
    """The tab buttons for the tabs that have at least one shown panel."""
    ids = {pid for pid, _ in shown}
    buttons = "".join(
        f'<button type="button" role="tab" id="tab-{tid}" data-tab-btn="{tid}" '
        f'aria-selected="{"true" if i == 0 else "false"}">{escape_html(label)}</button>'
        for i, (tid, label, pids) in enumerate(TABS) if ids & set(pids))
    return f'<nav class="tabs" role="tablist" aria-label="Report sections">{buttons}</nav>'


def _json_for_script(value: object) -> str:
    """JSON that is safe inside <script type="application/json">: no '<' to end the tag or
    open a comment, no '&'."""
    return (json.dumps(value, ensure_ascii=True, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def _where(data: dict) -> str:
    """A plain warning when these failures do not come from a recorded run in this folder."""
    if data["runs"] or not data["clusters"]:
        return ""
    return ('<p class="stale"><b>No triage has run in this folder.</b> These failures are left over '
            f'from an earlier import. You are looking at <code>{escape_html(data["folder"])}</code>. Run '
            "<code>tessella triage</code> in your project's folder, or "
            "<code>tessella review</code> with a CI run's link.</p>")


@dataclass
class LivePage:
    """What only the live dashboard has: the form token that lets the board record a decision,
    the links to the served test reports, and the signed-in reviewer."""

    csrf: str = ""
    links: list[dict] = field(default_factory=list)
    reviewer: str | None = None


_LEDES = {
    "cases": "Each failure against the tickets already filed, so nothing known is filed twice. "
             "Select a test for its evidence.",
    "funnel": "All runs: how much of the noise became something a person had to read.",
    "saved": "What reviewing Tessella's work cost, against what doing the same work by hand would have.",
    "trust": "How often a person approved what Tessella drafted.",
    "outcomes": "Approving a draft says a person believed it. This is whether the ticket turned "
                "out to be worth filing.",
    "compare": "Are things getting better or worse?",
    "runs": "One row per triage. Clusters that return run after run are the ones worth fixing at the source.",
    "evidence": "A verdict has to cite evidence that was collected before the model ran.",
    "models": "Every model call, from the audit log. Local means it stayed on your machine or network.",
}
_LIVE_FOOTER = ("Served from this machine: screenshots come from it and decisions stay on it "
                "until you file a ticket. Nothing is fetched from elsewhere.")
_SAVED_FOOTER = ("Nothing on this page was fetched. It is one file with no scripts or fonts from "
                 "elsewhere, so it can be attached to a CI run or sent as is.")


def _panel_builders(data: dict, live: bool) -> dict:
    """Each panel's id with a function that draws it (only the shown ones are drawn)."""
    def with_take(pid: str, built: tuple[str, str], escape_take: bool = True):
        """A panel whose builder returns (body, takeaway)."""
        body, take = built
        return lambda: panel(pid, _LEDES[pid], body, escape_html(take) if escape_take else take)

    return {
        "cases": lambda: panel("cases", _LEDES["cases"], cases.failures(data, live)),
        "funnel": with_take("funnel", panels.funnel(data["totals"])),
        "saved": lambda: panel("saved", _LEDES["saved"], time_saved(data)),
        "trust": lambda: panel("trust", _LEDES["trust"], panels.trust(data)),
        "outcomes": lambda: panel("outcomes", _LEDES["outcomes"], panels.outcomes(data)[0]),
        "compare": with_take("compare", panels.trend(data), escape_take=False),
        "runs": with_take("runs", panels.runs(data)),
        "evidence": lambda: panel("evidence", _LEDES["evidence"], panels.evidence(data)),
        "models": lambda: panel("models", _LEDES["models"], panels.models(data)),
    }


def _shown(view: str) -> list[tuple[str, str]]:
    """The panels the view shows, in order: all of them, or the short page's."""
    shown = [(pid, title) for pid, title in PANELS if view == "full" or pid in SUMMARY_PANELS]
    if view == "management":
        shown.sort(key=lambda pt: SUMMARY_PANELS.index(pt[0]))
    return shown


def _controls(shown: list[tuple[str, str]]) -> str:
    """The panel menu: a checkbox to show each panel and buttons to move it."""
    return "".join(
        f'<li data-panel-row="{pid}"><label><input type="checkbox" data-show="{pid}" checked> '
        f'{escape_html(title)}</label><span class="mv">'
        f'<button type="button" data-move="up" data-for="{pid}" aria-label="Move {escape_html(title)} up">Up</button>'
        f'<button type="button" data-move="down" data-for="{pid}" aria-label="Move {escape_html(title)} down">Down</button>'
        "</span></li>" for pid, title in shown)


def _nav(live: LivePage | None) -> str:
    """Who is signed in, and links to the served test reports (live page only)."""
    if live is None:
        return ""
    who = (f'<span class="who">Signed in as <strong>{escape_html(live.reviewer)}</strong></span>'
           if live.reviewer else "")
    return who + "".join(f'<a class="navlink" href="{escape_html(r["url"])}" target="_blank" rel="noopener">'
                         f'{escape_html(r["name"])} &#8599;</a>' for r in live.links)


def _header(data: dict, view: str) -> dict[str, str]:
    """The page's title, project, time, source and headline."""
    full = view == "full"
    kind = "summary" if view == "management" else "report"
    return {
        "title": f'Tessella {kind} for {escape_html(data["project"])}',
        "project": escape_html(data["project"]),
        "generated": escape_html(readable_time(data["generated_at"])),
        "source": f'<code title="{escape_html(data["source"])}">{escape_html(data["folder"])}</code>',
        "headline": (cases.action(data["board"]) if full and data["board"]["has"]
                     else panels.headline(data["totals"], data["time"])),
        "kpis": cases.kpis(data) if full else "",
        "stale": _where(data) if full else "",
    }


def render(data: dict, view: str = "full", live: LivePage | None = None) -> str:
    """The page. `live` is given when the dashboard server serves it: it carries the form
    token, the report links and the reviewer. `view="management"` keeps only SUMMARY_PANELS."""
    view = view if view in VIEWS else "full"
    shown = _shown(view)
    builders = _panel_builders(data, live is not None)
    sections = {
        **_header(data, view),
        "view": view,
        "summary": ",".join(SUMMARY_PANELS),
        "details": _json_for_script(data["details"] if view == "full" else {}),
        "tabs": _tabs(shown) if view == "full" else "",
        "nav": _nav(live),
        "board_json": json.dumps(data["board_name"] or ""),
        "live": "true" if live else "false",
        # The form token, so the live board can record a decision. Only the dashboard server
        # serves it, and only on its own origin: another site cannot read the page.
        "csrf": escape_html(live.csrf) if live and live.csrf and view == "full" else "",
        "footer": _LIVE_FOOTER if live else _SAVED_FOOTER,
        "panels": "".join(builders[pid]() for pid, _ in shown),
        "panel_controls": _controls(shown),
    }
    # One pass over the template, so text inside a value (a test title that happens to
    # contain "{{cases}}") is never expanded as a placeholder.
    return re.sub(r"\{\{(\w+)\}\}", lambda m: sections.get(m.group(1), m.group(0)),
                  TEMPLATE.read_text())


def write(settings: Settings, out: Path, view: str = "full") -> Path:
    """Build the page from the store and write it to `out`. Returns the path."""
    data = build(settings, Store(settings.storage.path))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(data, view=view), encoding="utf-8")
    return out
