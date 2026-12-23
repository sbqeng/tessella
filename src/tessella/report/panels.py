"""The summary panels of the page, each a function from the report's data to HTML."""

from __future__ import annotations

import math

from tessella.board import outcomes as outcomes_mod
from tessella.report.data import LABELS, MIN_DECISIONS_FOR_TREND, MIN_OUTCOMES_FOR_RATE
from tessella.report.text import escape_html, hours, readable_time
from tessella.words import plural

# Panels in their default order: (id, title). The page lets the reader hide and reorder them.
PANELS = [
    ("cases", "Failures and what to do"),
    ("compare", "Compared with the previous run"),
    ("saved", "Time saved"),
    ("funnel", "From failures to tickets"),
    ("trust", "Do reviewers agree?"),
    ("outcomes", "What happened to the tickets"),
    ("runs", "Runs"),
    ("evidence", "How well verdicts are backed"),
    ("models", "Models and data"),
]
# The full page in three tabs, so each question has one place: what this run means, what
# Tessella is worth, and how it is set up. (id, label, panels)
TABS = [
    ("run", "This run", ("cases", "compare")),
    ("value", "Value", ("saved", "funnel", "trust", "outcomes")),
    ("setup", "Setup", ("runs", "evidence", "models")),
]
MAX_FUNNEL_TILES = 48


def swatch(cat: str) -> str:
    """The small coloured square that marks a category."""
    return f'<span class="sw cat-{escape_html(cat)}" aria-hidden="true"></span>'


def panel(pid: str, lede: str, body: str, take: str = "") -> str:
    """A panel of the page: its title bar and menu, its tab, the one-line takeaway, the lede and
    the body."""
    title = dict(PANELS)[pid]
    tab = next((t for t, _, pids in TABS if pid in pids), "run")
    return (
        f'<section class="panel p-{pid}" data-panel="{pid}" data-tab="{tab}" aria-labelledby="h-{pid}">'
        f'<div class="ph"><span class="grip" aria-hidden="true" title="Drag to move"></span>'
        f'<h2 id="h-{pid}">{escape_html(title)}</h2>'
        f'<button type="button" class="pm" data-menu="{pid}" aria-haspopup="menu" '
        f'aria-label="Options for {escape_html(title)}">&#8943;</button></div>'
        f'<div class="pb">'
        + (f'<p class="take">{take}</p>' if take else "")
        + (f'<p class="lede">{lede}</p>' if lede else "")
        + f"{body}</div></section>")


def headline(t: dict, time: dict) -> str:
    """The page's opening sentence: failures, clusters, drafts, decisions, tickets and net time
    saved."""
    if not t["failures"]:
        return ("No failures are stored yet. Run <code>tessella triage</code> on a test report, "
                "then build this page again.")
    parts = [f"{plural(t['failures'], 'failure')} became {plural(t['clusters'], 'cluster')}."]
    if t["drafted"]:
        parts.append(f"{plural(t['drafted'], 'draft')} for a person to review.")
    if t["decided"]:
        parts.append(f"{t['approved']} approved, {t['rejected']} rejected.")
    if t["filed"]:
        parts.append(f"{plural(t['filed'], 'ticket')} filed.")
    if t["open"]:
        parts.append(f"{t['open']} still waiting in the queue.")
    if time["has_data"]:
        parts.append(f'Net time saved: <span id="h-net">{hours(time["net_min"])}</span>'
                     f"{' (estimate)' if time['assumed'] else ''}.")
    return " ".join(parts)


def funnel(t: dict) -> tuple[str, str]:
    """Rows of tiles, one row per stage. Each tile stands for `unit` failures or clusters,
    so the rows visibly shrink as grouping and review remove work."""
    stages = [
        ("Failures", t["failures"]), ("Clusters", t["clusters"]), ("Drafts", t["drafted"]),
        ("Approved", t["drafted_approved"]), ("Tickets filed", t["drafted_filed"]),
    ]
    top = max((v for _, v in stages), default=0)
    unit = max(1, math.ceil(top / MAX_FUNNEL_TILES))
    rows = "".join(
        f'<li><span class="lbl">{escape_html(name)}</span><b>{v}</b>'
        f'<span class="units" aria-hidden="true">{"<i></i>" * (math.ceil(v / unit) if v else 0)}</span></li>'
        for name, v in stages)
    notes = ""
    if unit > 1:
        notes += f'<p class="note">Each tile stands for {unit}.</p>'
    if t["decided"] > t["drafted_reviewed"]:
        extra = t["decided"] - t["drafted_reviewed"]
        notes += (f'<p class="note">{plural(extra, "more cluster")} '
                  f'{"was" if extra == 1 else "were"} decided without a draft, so '
                  f'{"it is" if extra == 1 else "they are"} not counted in the last three steps.</p>')
    if not t["failures"]:
        take = ""
    elif t["clusters"] == t["failures"]:
        take = "Every failure was its own cluster, so grouping saved nothing here."
    else:
        take = (f"A person reads {plural(t['clusters'], 'cluster')} instead of "
                f"{plural(t['failures'], 'failure')}.")
    return f'<ol class="rows funnel">{rows}</ol>{notes}', take


def outcomes(data: dict) -> tuple[str, str]:
    """The ticket outcomes panel: how many closed tickets were fixed, and each outcome's count.
    Returns (body, takeaway)."""
    o = data["outcomes"]
    if not o["filed"]:
        return ('<p class="empty">No ticket filed yet. Approve a draft in <code>tessella queue</code>, '
                "then run <code>tessella sync</code> later to see whether the ticket was fixed or "
                "closed as not a bug.</p>"), ""
    if not o["checked"]:
        return (f'<p class="empty">{plural(o["filed"], "ticket")} filed, none checked yet. Run '
                "<code>tessella sync</code> to read their status from Jira. It only reads; it never "
                "changes a ticket.</p>"), ""
    c = o["counts"]
    if o["closed"]:
        head = (f'<p class="big">{c.get("fixed", 0)} of {o["closed"]}</p>'
                '<p class="sub">closed tickets were fixed</p>')
    else:
        head = (f'<p class="big">{c.get("open", 0)}</p>'
                '<p class="sub">tickets still open, none closed yet</p>')
    top = max(c.values()) or 1
    meters = "".join(
        f'<li><span class="lbl">{escape_html(outcomes_mod.LABELS[k])}</span><b>{c[k]}</b>'
        f'<span class="bar"><i style="width:{c[k] / top * 100:.1f}%"></i></span></li>'
        for k in outcomes_mod.OUTCOMES if c.get(k))
    notes = []
    if o["closed"] and not o["enough"]:
        notes.append(f"Fewer than {MIN_OUTCOMES_FOR_RATE} closed tickets so far, too few to call a rate.")
    if o["median_fix_days"] is not None:
        notes.append(f"Fixed tickets took {o['median_fix_days']:g} days from filing to resolution (median).")
    if o["filed"] > o["checked"]:
        notes.append(f"{plural(o['filed'] - o['checked'], 'ticket')} not checked yet; run "
                     "<code>tessella sync</code> again.")
    notes.append(f"Last checked {escape_html(readable_time(o['last_checked']))}. \"Fixed\" means the board closed it "
                 "as done or resolved; a resolution the page does not recognise shows as "
                 "\"reason unclear\" instead of being guessed.")
    return (head + f'<ul class="rows meters">{meters}</ul>'
            + "".join(f'<p class="note">{n}</p>' for n in notes)), ""


def trend(data: dict) -> tuple[str, str]:
    """This run against the one before, as four numbers and bars for the recent runs."""
    t = data["trend"]
    if not t:
        return '<p class="empty">This fills in after your first triage.</p>', ""
    now, before = t[-1], t[-2] if len(t) > 1 else None
    rows = ""
    for key, label, more_is_bad in (("failed", "Failed tests", True), ("bugs", "Bugs", True),
                                    ("flaky", "Flaky tests", True), ("tickets", "With a ticket", False)):
        change = "first run"
        cls = "same"
        if before:
            delta = now[key] - before[key]
            change = "no change" if not delta else f'{"up" if delta > 0 else "down"} {abs(delta)}'
            cls = "same" if not delta else "bad" if (delta > 0) == more_is_bad else "good"
        rows += (f'<tr><th scope="row">{label}</th><td>{before[key] if before else "–"}</td>'
                 f'<td class="now">{now[key]}</td><td class="chg {cls}">{change}</td></tr>')
    table = ('<table class="trend"><thead><tr><th></th><th>Previous run</th><th>This run</th>'
             f'<th>Change</th></tr></thead><tbody>{rows}</tbody></table>')
    top = max(r["failed"] for r in t) or 1
    bars = "".join(
        f'<li title="{escape_html(readable_time(r["at"]))}: {r["failed"]} failed, {r["bugs"]} bugs, {r["flaky"]} flaky">'
        f'<b>{r["failed"]}</b><span class="stack" style="height:{max(4, round(r["failed"] / top * 100))}%">'
        f'<i class="bugs" style="flex:{r["bugs"]}"></i><i class="flaky" style="flex:{r["flaky"]}"></i>'
        f'<i class="other" style="flex:{r["failed"] - r["bugs"] - r["flaky"]}"></i></span>'
        f'<small>{escape_html(r["day"])}</small></li>' for r in t)
    chart = (f'<ul class="bars" aria-label="Failed tests per run">{bars}</ul><p class="legend">'
             '<i class="bugs"></i>Bugs <i class="flaky"></i>Flaky <i class="other"></i>Other</p>')
    if not before:
        take = f"First run: {plural(now['failed'], 'test')} failed."
    elif now["failed"] == before["failed"]:
        take = f"The same number of failed tests as the previous run: {now['failed']}."
    else:
        delta = now["failed"] - before["failed"]
        take = f"{plural(abs(delta), 'failed test')} {'more' if delta > 0 else 'fewer'} than the previous run."
    return table + chart, escape_html(take)


def trust(data: dict) -> str:
    """The reviewer agreement panel: the share of drafts approved, per category, and why the rest
    were rejected."""
    tr, t = data["trust"], data["totals"]
    if not t["decided"]:
        return ('<p class="empty">No reviews yet. Approve or reject a draft in the queue and '
                "the result shows up here.</p>")
    pct = round(t["approved"] / t["decided"] * 100)
    out = [f'<p class="big">{pct}%</p>'
           f'<p class="sub">{t["approved"]} of {plural(t["decided"], "reviewed cluster")} approved</p>']
    top = max(max(v["approved"] + v["rejected"] for v in tr["per_category"].values()), 1)
    out.append('<ul class="rows split">')
    for cat, v in tr["per_category"].items():
        out.append(
            f'<li><span class="lbl">{swatch(cat)}{escape_html(LABELS[cat])}</span>'
            f'<b>{v["approved"]} / {v["rejected"]}</b>'
            '<span class="bar">'
            f'<i class="ok" style="width:{v["approved"] / top * 100:.1f}%"></i>'
            f'<i class="no" style="width:{v["rejected"] / top * 100:.1f}%"></i></span></li>')
    out.append("</ul>")
    out.append('<p class="key"><span class="sw ok"></span>approved '
               '<span class="sw no"></span>rejected</p>')
    if tr["reasons"]:
        why = ", ".join(f"{escape_html(k.replace('_', ' '))} {v}" for k, v in tr["reasons"].items())
        out.append(f'<p class="note">Rejected because: {why}.</p>')
    if not tr["enough"]:
        out.append(f'<p class="note">Fewer than {MIN_DECISIONS_FOR_TREND} reviews so far, '
                   "too few to read a trend. The percentage firms up as reviews accumulate.</p>")
    return "".join(out)


def evidence(data: dict) -> str:
    """The evidence panel: how many verdicts cite evidence, were re-run, have a screenshot."""
    ev = data["evidence"]
    if not ev["judged"]:
        return '<p class="empty">Evidence stats appear after the first judged cluster.</p>'

    def meter(label: str, value: float | None) -> str:
        """One labelled percentage bar."""
        v = value or 0
        return (f'<li><span class="lbl">{escape_html(label)}</span><b>{v:.0%}</b>'
                f'<span class="bar"><i style="width:{v * 100:.1f}%"></i></span></li>')

    return (
        f'<p class="sub">{ev["avg_items"]} pieces of evidence per judged cluster on average</p>'
        '<ul class="rows meters">'
        + meter("Verdict cites its evidence", ev["citing_evidence"])
        + meter("Test re-run to check it", ev["with_rerun"])
        + meter("Has a screenshot", ev["with_screenshot"])
        + "</ul>")


def models(data: dict) -> str:
    """The models panel: whether any call left the network, and every model by role with its call
    count."""
    m = data["models"]
    if not m["calls"]:
        return ('<p class="empty">No model calls are logged. Triage with a model configured and '
                "each call is written to the audit log.</p>")
    if m["cloud_calls"] == 0:
        verdict = (f'<p class="big">0</p><p class="sub">of {plural(m["calls"], "model call")} '
                   f'left your network ({escape_html(", ".join(m["hosts"]))})</p>')
    else:
        verdict = (f'<p class="big">{m["cloud_calls"]}</p><p class="sub">of '
                   f'{plural(m["calls"], "model call")} went to a cloud model '
                   f'({escape_html(", ".join(m["hosts"]))}); {m["human_approved"]} approved by a person</p>')
    rows = "".join(
        f'<tr><td>{escape_html(g["role"])}</td><td>{escape_html(g["model"])}</td><td>{escape_html(g["location"])}</td>'
        f'<td class="num">{g["calls"]}</td><td class="num">{g["images"]}</td>'
        f'<td>{escape_html(readable_time(g["first"]))}</td></tr>' for g in m["groups"])
    classes = ", ".join(f"{escape_html(k)} ({v})" for k, v in m["data_classes"].items()) or "none"
    p = m["policy"]
    return (
        '<div class="split2"><div>' + verdict
        + f'<p class="note">Data sent: {classes}.</p></div><div>'
        '<div class="scroll"><table><thead><tr><th>Role</th><th>Model</th><th>Where</th>'
        '<th class="num">Calls</th><th class="num">Images</th><th>First call</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
        f'<p class="note">Policy for cloud models allows '
        f'{escape_html(", ".join(p["may_leave"]) or "nothing")} and never sends '
        f'{escape_html(", ".join(p["never_leaves"]))}. The audit log lists calls that were made; a call '
        "the policy refused is stopped before it is logged, so it is not counted here.</p>"
        "</div></div>")


def runs(data: dict) -> tuple[str, str]:
    """The runs panel: failures per run as bars, a table of recent runs, and clusters that came
    back. Returns (body, takeaway)."""
    runs = data["runs"]
    if not runs:
        return ('<p class="empty">Run history starts with your next <code>tessella triage</code>. '
                "Each run adds one row, so repeat failures can be told apart from new ones.</p>"), ""
    last = runs[-12:]
    top = max(r["failures"] for r in last) or 1
    w, h, gap = 22, 64, 6
    bars = "".join(
        f'<rect x="{i * (w + gap)}" y="{h - max(r["failures"] / top * h, 2):.1f}" width="{w}" '
        f'height="{max(r["failures"] / top * h, 2):.1f}" rx="3"><title>{escape_html(readable_time(r["at"]))}: '
        f'{r["failures"]} failures, {r["clusters"]} clusters</title></rect>'
        for i, r in enumerate(last))
    svg = (f'<svg class="runs" viewBox="0 0 {len(last) * (w + gap)} {h}" role="img" '
           f'aria-label="Failures per run, oldest on the left">{bars}</svg>')
    rows = "".join(
        f'<tr><td>{escape_html(readable_time(r["at"]))}</td><td class="num">{r["failures"]}</td>'
        f'<td class="num">{r["clusters"]}</td><td class="num">{r["recalled"]}</td>'
        f'<td class="num">{r["drafted"]}</td></tr>' for r in reversed(last))
    table = ('<div class="scroll"><table><thead><tr><th>Run</th><th class="num">Failures</th>'
             '<th class="num">Clusters</th><th class="num">Judged before</th>'
             f'<th class="num">Drafts</th></tr></thead><tbody>{rows}</tbody></table></div>')
    back = ""
    if data["recurring"]:
        items = "".join(
            f'<li><b>{r["runs"]} runs</b> <span>{escape_html(r["title"] or r["signature"][:8])}</span></li>'
            for r in data["recurring"][:6])
        back = f'<h3>Came back</h3><ul class="back">{items}</ul>'
        take = (f"{plural(len(data['recurring']), 'cluster')} showed up in more than one run.")
    else:
        take = ("No cluster has appeared in more than one run." if len(runs) > 1
                else "One run recorded so far.")
    return f'<div class="split2 runs-split"><div>{svg}{back}</div><div>{table}</div></div>', take
