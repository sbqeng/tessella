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
from pathlib import Path

from tessella.config import Settings
from tessella.memory.store import Store
from tessella.report import cases, panels
from tessella.report.data import build
from tessella.report.panels import PANELS, TABS, panel
from tessella.report.saved import time_saved
from tessella.report.text import escape_html, readable_time

__all__ = ["PANELS", "SUMMARY_PANELS", "TABS", "VIEWS", "build", "render", "write"]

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


def render(data: dict, live: bool = False, view: str = "full", csrf: str | None = None,
           links: list[dict] | None = None, reviewer: str | None = None) -> str:
    """The page. `live` is set when the review queue serves it: it links back to the queue
    and offers an auto-refresh option. `view="management"` keeps only SUMMARY_PANELS."""
    if view not in VIEWS:
        view = "full"
    t = data["totals"]
    compare_body, compare_take = panels.trend(data)
    outcomes_body, _ = panels.outcomes(data)
    funnel_body, funnel_take = panels.funnel(t)
    runs_body, runs_take = panels.runs(data)
    all_panels = {
        "cases": lambda: panel("cases", "Each failure against the tickets already filed, so "
                                "nothing known is filed twice. Select a test for its evidence.",
                                cases.failures(data, live)),
        "funnel": lambda: panel("funnel", "All runs: how much of the noise became something a person had "
                                 "to read.", funnel_body, escape_html(funnel_take)),
        "saved": lambda: panel("saved", "What reviewing Tessella's work cost, against what doing "
                                "the same work by hand would have.", time_saved(data)),
        "trust": lambda: panel("trust", "How often a person approved what Tessella drafted.",
                                panels.trust(data)),
        "outcomes": lambda: panel("outcomes", "Approving a draft says a person believed it. This "
                                   "is whether the ticket turned out to be worth filing.",
                                   outcomes_body),
        "compare": lambda: panel("compare", "Are things getting better or worse?",
                                  compare_body, compare_take),
        "runs": lambda: panel("runs", "One row per triage. Clusters that return run after run "
                               "are the ones worth fixing at the source.", runs_body,
                               escape_html(runs_take)),
        "evidence": lambda: panel("evidence", "A verdict has to cite evidence that was collected "
                                   "before the model ran.", panels.evidence(data)),
        "models": lambda: panel("models", "Every model call, from the audit log. Local means it "
                                 "stayed on your machine or network.", panels.models(data)),
    }
    shown = [(pid, title) for pid, title in PANELS
             if view == "full" or pid in SUMMARY_PANELS]
    if view == "management":
        shown.sort(key=lambda pt: SUMMARY_PANELS.index(pt[0]))
    shown_panels = "".join(all_panels[pid]() for pid, _ in shown)
    controls = "".join(
        f'<li data-panel-row="{pid}"><label><input type="checkbox" data-show="{pid}" checked> '
        f'{escape_html(title)}</label><span class="mv">'
        f'<button type="button" data-move="up" data-for="{pid}" aria-label="Move {escape_html(title)} up">Up</button>'
        f'<button type="button" data-move="down" data-for="{pid}" aria-label="Move {escape_html(title)} down">Down</button>'
        "</span></li>" for pid, title in shown)
    sections = {
        "title": (f'Tessella summary for {escape_html(data["project"])}' if view == "management"
                  else f'Tessella report for {escape_html(data["project"])}'),
        "view": view,
        "summary": ",".join(SUMMARY_PANELS),
        "details": _json_for_script(data["details"] if view == "full" else {}),
        "project": escape_html(data["project"]),
        "generated": escape_html(readable_time(data["generated_at"])),
        "source": f'<code title="{escape_html(data["source"])}">{escape_html(data["folder"])}</code>',
        "headline": (cases.action(data["board"]) if view == "full" and data["board"]["has"]
                     else panels.headline(t, data["time"])),
        "kpis": cases.kpis(data) if view == "full" else "",
        "tabs": _tabs(shown) if view == "full" else "",
        "nav": ((f'<span class="who">Signed in as <strong>{escape_html(reviewer)}</strong></span>' if reviewer else "")
                + "".join(f'<a class="navlink" href="{escape_html(r["url"])}" target="_blank" rel="noopener">'
                          f'{escape_html(r["name"])} &#8599;</a>' for r in links or [])),
        "stale": _where(data) if view == "full" else "",
        "board_json": json.dumps(data["board_name"] or ""),
        "live": "true" if live else "false",
        # The queue's form token, so the live board can record a decision. Only the queue
        # serves this, and only on its own origin: another site cannot read the page.
        "csrf": escape_html(csrf) if live and csrf and view == "full" else "",
        "footer": ("Served from this machine: screenshots come from it and decisions stay on it "
                   "until you file a ticket. Nothing is fetched from elsewhere." if live else
                   "Nothing on this page was fetched. It is one file with no scripts or fonts from "
                   "elsewhere, so it can be attached to a CI run or sent as is."),
        "panels": shown_panels,
        "panel_controls": controls,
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
