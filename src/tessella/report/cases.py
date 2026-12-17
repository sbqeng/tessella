"""The failures: the table, the board of cards, and the key numbers and action above them."""

from __future__ import annotations

from pathlib import Path

from tessella.report.data import LABELS, MAX_CASE_ROWS
from tessella.report.panels import swatch
from tessella.report.text import escape_html, hours, readable_time, safe_url
from tessella.words import plural

BOARD_LABELS = {"on_board": "Already on the board", "likely_on_board": "Probably on the board",
                "new": "New: draft ready", "your_call": "Needs your decision", "decided": "Decided",
                "pending": "Not analysed"}


def ticket_links(links: list[dict]) -> str:
    """Ticket keys as links (only http and https), separated by commas."""
    out = []
    for link in links:
        url, key = safe_url(link.get("url")), escape_html(link["key"])
        out.append(f'<a href="{escape_html(url)}" rel="noopener noreferrer">{key}</a>' if url else key)
    return ", ".join(out)


_PENDING = {"status": "pending", "note": "", "links": [], "latest": False}
_SWITCH = ('<div class="vt" role="group" aria-label="Show failures as">'
           '<button type="button" data-fview="table" aria-pressed="true">Table</button>'
           '<button type="button" data-fview="board" aria-pressed="false">Board</button></div>')


def _sorted_clusters(data: dict) -> list[dict]:
    """The latest run's clusters first; within a run what most needs a person first: open
    bug drafts, then other drafts, then the rest."""
    order = {sig: i for i, sig in enumerate(data["board"]["latest"])}
    need = {"product_bug": 0, "test_bug": 1}
    return sorted(data["clusters"], key=lambda c: (
        c["signature"] not in order, c["state"] != "open",
        need.get(c["category"], 2) if c["has_draft"] else 3, order.get(c["signature"], 0)))


def _test_rows(cluster: dict, status: dict, run_known: bool) -> list[str]:
    """One table row per test of a cluster, with its verdict, board status, ticket and what to do."""
    confidence = f" {cluster['confidence']:.0%}" if cluster["confidence"] is not None else ""
    badge = f'<span class="st st-{escape_html(status["status"])}">{escape_html(_badge(status))}</span>'
    old = "" if status["latest"] or not run_known else " class=old"
    return [f'<tr id="case-{escape_html(test["id"])}" data-case="{escape_html(test["id"])}"{old}>'
            f'<td class="test">{escape_html(test["title"])}</td>'
            f'<td data-label="Verdict">{swatch(cluster["category"])}'
            f'{escape_html(LABELS[cluster["category"]])}{confidence}</td>'
            f'<td data-label="Board">{badge}</td>'
            f'<td data-label="Ticket">{ticket_links(status["links"])}</td>'
            f'<td class="todo">{escape_html(status["note"])}</td></tr>'
            for test in cluster["tests"]]


def _rows(data: dict) -> list[str]:
    """Every test's row, the latest run's first, with a separator before the older ones."""
    board_view = data["board"]
    rows, separated = [], False
    for cluster in _sorted_clusters(data):
        status = board_view["status"].get(cluster["signature"]) or _PENDING
        if not status["latest"] and not separated and board_view["latest"]:
            separated = True
            rows.append('<tr class="sep"><td colspan="5">Not in the latest run</td></tr>')
        rows += _test_rows(cluster, status, bool(board_view["latest"]))
    return rows


def failures(data: dict, live: bool = False) -> str:
    """Every failure once: the latest run's first, each with its board status, its ticket and
    what to do; failures from earlier runs below, marked as such. Click a test for details."""
    if not data["clusters"]:
        return '<p class="empty">No cases stored.</p>'
    rows = _rows(data)
    more = ""
    if len(rows) > MAX_CASE_ROWS:
        more = (f'<p class="note">Showing {MAX_CASE_ROWS} of {len(rows)} rows, the latest run '
                "first.</p>")
        rows = rows[:MAX_CASE_ROWS]
    table = ('<div class="scroll"><table class="cases"><thead><tr><th>Test</th><th>Verdict</th>'
             '<th>Board</th><th>Ticket</th><th>What to do</th></tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table></div>{more}')
    return (_SWITCH + f'<div data-fview-pane="table">{table}</div>'
            f'<div data-fview-pane="board" hidden>{_kanban(data, live)}</div>')


def _badge(st: dict) -> str:
    """The Board column in words: what kind of decision this is, not just that one is needed."""
    kind = {"flaky": "Flaky: draft ready", "environment": "Environment problem",
            "test_data": "Test data problem", "unknown": "Unclear: needs a person"}
    if st["status"] in ("your_call", "new") and st.get("category") in kind:
        return kind[st["category"]]
    if st.get("unfiled"):
        return "Approved, not filed"
    return BOARD_LABELS[st["status"]]


# The triage board's columns, left to right: what needs a person first.
KANBAN = ["new", "likely_on_board", "your_call", "on_board", "decided", "pending"]
# Where a card can be dropped on the live page, and what that records. (action, reason, label)
DROPS = [("approve", "", "Approve and file"), ("reject", "duplicate", "Duplicate"),
         ("reject", "flaky", "Flaky test"), ("reject", "test_bug", "Test or setup problem"),
         ("reject", "no_action", "No action needed")]


def _card(cluster: dict, status: dict, live: bool) -> str:
    """One cluster as a card on the board. On the live page an open card can be dragged and
    has a Decide button; a screenshot shows as a thumbnail."""
    lead = cluster["lead"]
    is_open = cluster["state"] == "open"
    confidence = f" {cluster['confidence']:.0%}" if cluster["confidence"] is not None else ""
    thumb = (f'<img class="thumb" loading="lazy" alt="" src="/cases/{escape_html(lead.id)}/image/0">'
             if live and lead.screenshots and Path(lead.screenshots[0]).is_file() else "")
    links = ticket_links(status["links"])
    decide = (f'<button type="button" class="decide" data-decide="{escape_html(lead.id)}">Decide</button>'
              if live and is_open else "")
    tests = f' · {plural(len(cluster["tests"]), "test")}' if len(cluster["tests"]) > 1 else ""
    return (f'<article class="card" data-case="{escape_html(lead.id)}" data-open="{int(is_open)}" '
            f'data-draft="{int(bool(lead.draft))}" draggable="{"true" if live and is_open else "false"}">'
            f'{thumb}<p class="ct">{escape_html(cluster["tests"][0]["title"])}</p>'
            f'<p class="cm">{swatch(cluster["category"])}{escape_html(LABELS[cluster["category"]])}'
            f'{confidence}{tests}</p>'
            + (f'<p class="cl">{links}</p>' if links else "")
            + f'<p class="cn">{escape_html(status["note"])}</p>{decide}</article>')


def _column(status_name: str, cards: list[str]) -> str:
    """One column of the board: its heading with the count, and its cards."""
    label = escape_html(BOARD_LABELS[status_name])
    return (f'<section class="col col-{status_name}{"" if cards else " empty"}" aria-label="{label}">'
            f'<h3><span class="st st-{status_name}">{label}</span> <b>{len(cards)}</b></h3>'
            + ("".join(cards) or '<p class="none">None</p>') + "</section>")


def _drops(live: bool) -> str:
    """On the live page, the places a card can be dropped to decide it; else a read-only note."""
    if not live:
        return ('<p class="note">Read-only in a saved report. To decide, run '
                "<code>tessella review</code> with this run's link.</p>")
    zones = "".join(
        f'<div class="drop" data-action="{action}" data-reason="{reason}"'
        f'{" data-needs-draft" if action == "approve" else ""}>{escape_html(label)}</div>'
        for action, reason, label in DROPS)
    return (f'<div class="drops" aria-label="Drop a card here to decide it">{zones}</div>'
            '<p class="note">Drag a waiting card onto a decision, or open it to decide. '
            "You confirm each drag; approving files it to the board.</p>")


def _kanban(data: dict, live: bool) -> str:
    """The latest run as cards in columns by board status. On the live page (the queue's
    /report), a waiting card can be dragged onto a decision; the saved file is read-only."""
    board_view = data["board"]
    if not board_view["latest"]:
        return '<p class="empty">The board shows the latest run. Run <code>tessella triage</code>.</p>'
    by_signature = {c["signature"]: c for c in data["clusters"]}
    columns: dict[str, list[str]] = {name: [] for name in KANBAN}
    for signature in board_view["latest"]:
        cluster, status = by_signature.get(signature), board_view["status"].get(signature)
        if cluster is not None and status is not None:
            columns[status["status"]].append(_card(cluster, status, live))
    shown = "".join(_column(name, columns[name]) for name in KANBAN if columns[name] or name in KANBAN[:4])
    return f'{_drops(live)}<div class="kanban">{shown}</div>'


def kpis(data: dict) -> str:
    """Four numbers at the top of the full page, in place of a sentence that repeated them."""
    b, time = data["board"], data["time"]
    c = b["counts"]
    to_review = c.get("new", 0) + c.get("likely_on_board", 0)
    if time["has_data"]:
        saved = (f'<span id="h-net">{hours(time["net_min"])}</span>'
                 + (' <span class="basis b-assumed">estimate</span>' if time["assumed"] else ""))
    else:
        saved = "\u2014"

    def tile(label: str, value: str, sub: str = "", cls: str = "") -> str:
        """One of the key numbers: a label, the value and a line under it."""
        return (f'<div class="kpi {cls}"><span class="kl">{escape_html(label)}</span>'
                f'<b class="kv">{value}</b>' + (f'<span class="ks">{escape_html(sub)}</span>' if sub else "")
                + "</div>")

    latest = f"run of {readable_time(b['at'])}" if b["at"] else "no run recorded yet"
    return ('<div class="kpis">'
            + tile("Failures in the latest run", str(b["failures"]), latest)
            + tile("Already on the board", str(c.get("on_board", 0)), "no new ticket needed",
                   "k-on_board")
            + tile("Drafts to review", str(to_review),
                   f"{c.get('likely_on_board', 0)} may be duplicates" if c.get("likely_on_board")
                   else "new bugs, fully drafted", "k-new")
            + (tile("Net time saved", saved, "all runs, after review time") if time["has_data"]
               else tile("Time saved", saved, "nothing reviewed yet"))
            + "</div>")


def action(b: dict) -> str:
    """The full page's headline: what a person has to do about the latest run. The counts
    themselves are in the key numbers right under it."""
    c = b["counts"]
    new, likely, call = c.get("new", 0), c.get("likely_on_board", 0), c.get("your_call", 0)
    todo = []
    if new or likely:
        todo.append(f"Review {plural(new + likely, 'draft')}"
                    + (f" ({likely} may already be on the board)" if likely else ""))
    if call:
        todo.append(f"decide {plural(call, 'failure')} that {'is' if call == 1 else 'are'} "
                    "not a bug ticket")
    if not todo:
        return ("Nothing new to file: every failure in the latest run is already on the board "
                "or decided.")
    line = " and ".join(todo)
    return line[0].upper() + line[1:] + "."
