"""The "Time saved" panel: the ledger of manual work avoided against review time, where every
input says whether it was measured, calibrated or assumed (see `timevalue`)."""

from __future__ import annotations

from tessella.report import timevalue
from tessella.report.text import escape_html, hours, minutes_number
from tessella.words import plural


def _basis(kind: str, detail: str = "") -> str:
    """A label that says where a number came from. Text, not just colour."""
    names = {"measured": "Measured", "calibrated": "Calibrated", "assumed": "Assumed",
             "partly": "Partly measured"}
    tail = f' <span class="why">{escape_html(detail)}</span>' if detail else ""
    return f'<span class="basis b-{kind}">{names[kind]}</span>{tail}'


_NOTHING_YET = ('<p class="empty">Nothing to count yet. Time saved comes from reviewed drafts and '
                "repeat failures. Review a draft in <code>tessella queue</code> and it starts here.</p>")
_CALIBRATE = ("Replace the assumed time with your team's own: run <code>tessella calibrate</code> "
              "on about five failures. It starts a stopwatch on a raw failure and stores the time.")


def _small(n: int) -> str:
    """A note when a median comes from fewer samples than make it steady."""
    return " (small sample)" if 0 < n < timevalue.SMALL_SAMPLE else ""


def _manual_basis(src: str, n: int) -> str:
    """Where a manual time comes from: calibrated (with its sample count) or assumed."""
    return _basis("calibrated", f"median of {n} timed{_small(n)}") if src == "calibrated" else _basis("assumed")


def _review_basis(r: dict) -> str:
    """Where the review time comes from: measured, partly measured, or assumed."""
    if r["src"] == "measured":
        return _basis("measured", f"median {r['median_s'] / 60:.1f} min each")
    if r["src"] == "partly measured":
        return _basis("partly", f"{r['untimed']} untimed, counted at the median {r['each_min']:.1f} min")
    return _basis("assumed")


def _avoid_rows(b: dict, c: dict, a: dict) -> str:
    """One ledger line per kind of work avoided: count x minutes each, and its source."""
    rates = {"ticket": (b["ticket_min"], _manual_basis(b["ticket_src"], b["n_ticket"])),
             "other": (b["other_min"], _manual_basis(b["other_src"], b["n_other"]))}
    kinds = [(c["approved_ticket"], plural(c["approved_ticket"], "approved bug draft"), "ticket", a["ticket_min"]),
             (c["approved_other"], f"{plural(c['approved_other'], 'approved cluster')} without a ticket",
              "other", a["other_min"]),
             (c["recalled"], f"{plural(c['recalled'], 'repeat failure')} not investigated again",
              "other", a["repeat_min"])]
    rows = "".join(
        f'<tr data-count="{count}" data-rate="{rate}" data-kind="avoid">'
        f'<td>{label} \u00d7 <span data-rate-text="{rate}">{minutes_number(rates[rate][0])}</span> min</td>'
        f'<td class="num" data-cell>{minutes_number(minutes)}</td><td>{rates[rate][1]}</td></tr>'
        for count, label, rate, minutes in kinds if count)
    return rows or '<tr><td colspan="3" class="dim">Nothing finished yet.</td></tr>'


def _review_row(r: dict) -> str:
    """The ledger line for time spent reviewing."""
    if not r["n"]:
        return '<tr><td colspan="3" class="dim">No reviews recorded yet.</td></tr>'
    untimed_text = f", {r['untimed']} estimated" if r["untimed"] else ""
    return (f'<tr><td>{plural(r["n"], "review")}: {r["timed"]} timed{untimed_text}</td>'
            f'<td class="num" data-cell-review>\u2212{minutes_number(r["total_min"])}</td>'
            f'<td>{_review_basis(r)}</td></tr>')


def _field(label: str, kind: str, step: str, value: float) -> str:
    """An input for one assumed number the reader may change on the page."""
    return (f'<label>{label}<input type="number" min="0" step="{step}" inputmode="numeric" '
            f'data-assume="{kind}" value="{value:g}"></label>')


def _uses_assumed_manual_time(b: dict, c: dict) -> tuple[bool, bool]:
    """Whether the ticket and the other manual rate are assumed and actually used."""
    return (b["ticket_src"] == "assumed" and bool(c["approved_ticket"]),
            b["other_src"] == "assumed" and bool(c["approved_other"] or c["recalled"]))


def _adjust(b: dict, c: dict, r: dict) -> str:
    """Only the assumed inputs can be edited; measured and calibrated ones are what they are."""
    ticket, other = _uses_assumed_manual_time(b, c)
    fields = ((_field("Minutes to investigate and write up a ticket by hand", "ticket", "1", b["ticket_min"])
               if ticket else "")
              + (_field("Minutes to investigate a failure by hand", "other", "1", b["other_min"]) if other else "")
              + (_field("Minutes to review one draft", "review", "0.5", r["each_min"]) if r["src"] == "assumed"
                 else ""))
    return f'<h3>Adjust the assumptions</h3><div class="fields">{fields}</div>' if fields else ""


def _notes(tv: dict, c: dict, r: dict) -> list[str]:
    """Notes under the ledger: run time, duplicates avoided, rejected and open drafts."""
    comp = tv["compute"]
    if comp["timed_runs"]:
        share = (f", {comp['model_seconds'] / comp['seconds']:.0%} of it waiting on models"
                 if comp["seconds"] and comp["model_seconds"] else "")
        notes = [f"Tessella ran for {hours(comp['seconds'] / 60)} across "
                 f"{plural(comp['timed_runs'], 'run')}{share}. That is not subtracted: nobody "
                 "waits on it."]
    else:
        notes = ["Run time is recorded from the next triage."]
    if tv["duplicates_avoided"]:
        notes.append(f"{plural(tv['duplicates_avoided'], 'duplicate ticket')} avoided by linking to "
                     "an existing one. Real, but not given a price, so not in the hours above.")
    if c["rejected"]:
        notes.append(f"{plural(c['rejected'], 'rejected draft')} earned no credit; reviewing "
                     f"{'it' if c['rejected'] == 1 else 'them'} took {minutes_number(r['rejected_min'])} min, "
                     "which is already in the review time.")
    if c["open"]:
        notes.append(f"{plural(c['open'], 'cluster')} still open earn nothing until someone "
                     "reviews them.")
    return notes


def _ctas(b: dict, c: dict, r: dict) -> str:
    """What would replace an assumed number with a measured one."""
    ctas = [_CALIBRATE] if any(_uses_assumed_manual_time(b, c)) else []
    if r["src"] in ("assumed", "partly measured", "none"):
        ctas.append("Review times are recorded when you review drafts in <code>tessella queue</code>.")
    return "".join(f'<p class="cta">{x}</p>' for x in ctas)


def _how(cap_min: float) -> str:
    """How the figure is counted, folded away under the ledger."""
    return (
        "<details><summary>How this is counted</summary>"
        "<p>Net = manual work avoided minus time spent reviewing.</p>"
        "<p>Manual work avoided counts only finished work that Tessella did: approved clusters it "
        "had a verdict for, and repeats of a failure that an earlier decision already covered. A "
        "rejected draft earns nothing, because the person did that work themselves. An open draft "
        "earns nothing until it is reviewed.</p>"
        f"<p>Review time runs from when a card was first shown, or from your previous decision if "
        f"that was later, up to {cap_min:.0f} minutes each so idle time is not counted. "
        "Reviews made before timing existed are counted at the median of the timed ones.</p>"
        "<p>Manual times come from <code>tessella calibrate</code>: the median of investigations "
        "your team timed. Until there are some, defaults are used and marked Assumed.</p></details>")


def _badge(tv: dict) -> str:
    """Which inputs are still assumed, or that none are."""
    if tv["assumed"]:
        return f'<p class="badge">Still assumed: {escape_html(", ".join(tv["assumed"]))}.</p>'
    return '<p class="badge good">Every input is measured or timed by your team.</p>'


def time_saved(data: dict) -> str:
    """The time-saved panel: the net figure, the ledger of work avoided against review time, and
    where each number comes from."""
    tv = data["time"]
    if not tv["has_data"]:
        return _NOTHING_YET
    b, c, a, r = tv["baseline"], tv["counts"], tv["avoided"], tv["review"]
    attrs = (f'data-ticket="{b["ticket_min"]}" data-other="{b["other_min"]}" '
             f'data-timed-total="{r["timed_total_min"]:.4f}" data-untimed="{r["untimed"]}" '
             f'data-review-each="{r["each_min"]:.4f}"')
    total_row = (f'<tr class="net"><td>Net time saved</td><td class="num" id="l-net">'
                 f'{minutes_number(tv["net_min"])}</td><td></td></tr>')
    return (
        f'<div id="saved" {attrs}>'
        '<div class="split2 saved-split"><div>'
        f'<p class="big"><span id="saved-out">{escape_html(hours(tv["net_min"]))}</span></p>'
        '<p class="sub">net, after the time spent reviewing</p>'
        f"{_badge(tv)}</div><div>"
        '<div class="scroll"><table class="ledger"><tbody>'
        f'<tr class="head"><td>Manual work avoided</td><td class="num" id="l-avoid">'
        f'{minutes_number(a["total_min"])}</td><td></td></tr>{_avoid_rows(b, c, a)}'
        f'<tr class="head"><td>Review time spent</td><td class="num" id="l-review">'
        f'\u2212{minutes_number(r["total_min"])}</td><td></td></tr>{_review_row(r)}'
        f"{total_row}</tbody></table></div>"
        '<p class="note">Minutes. Each line says where its number came from.</p>'
        f"</div></div>{_adjust(b, c, r)}{_ctas(b, c, r)}"
        '<ul class="notes">' + "".join(f"<li>{x}</li>" for x in _notes(tv, c, r)) + "</ul>"
        f"{_how(r['cap_min'])}</div>")
