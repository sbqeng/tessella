"""`tessella triage` and `tessella probe`: read a run's reports and recorded flows."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import typer
from rich.style import Style
from rich.table import Table
from rich.text import Text

from tessella import board, pipeline
from tessella.cli.common import CONFIG, app, console, offline_verdict, settings
from tessella.collect import collect_flows
from tessella.memory.store import Store
from tessella.probe.linker import link
from tessella.probe.mutators import all_mutations

_PAST = {"approve": "approved", "edit": "approved", "reject": "rejected"}


def _day_and_month(at) -> str:
    """A date as "12 Dec"."""
    return f"{at.day} {at:%b}"


def ticket_cell(lead, decision):
    """What became of a cluster: its earlier decision and ticket (the key links to the
    ticket in terminals that support it), a new draft, or a case left for review."""
    if decision is not None:
        done = f"{_PAST.get(decision.action, decision.action)} {_day_and_month(decision.at)}"
        if decision.reason:
            done += f" ({decision.reason})"
        if not decision.ticket_key:
            return Text(done + (" · no ticket" if decision.action != "reject" else ""))
        key = Text(decision.ticket_key,
                   style=Style(link=decision.ticket_url) if decision.ticket_url else "")
        return Text.assemble(key, f" · {done}")
    if lead.draft:
        return Text("new draft → queue")
    if lead.verdict:
        return Text(f"not filed ({lead.verdict.category}) → queue")
    return Text("→ queue")


def _decided_label(signature: str, decision) -> str:
    """A decided cluster in a few words: its ticket key, or the decision and the signature."""
    return decision.ticket_key or f"{_PAST.get(decision.action, decision.action)} {signature[:8]}"


def _json_row(signature: str, members, decision, status) -> dict:
    """One cluster for `tessella triage --json`: its tests, verdict, board status and decision."""
    lead = members[0]
    return {
        "board": status.status, "existing_tickets": status.tickets, "note": status.note,
        "signature": signature, "tests": len(members), "example": lead.title,
        "test_id": lead.test_id or None,
        "screenshots": sum(len(m.screenshots) for m in members),
        "category": lead.verdict.category if lead.verdict else None,
        "confidence": lead.verdict.confidence if lead.verdict else None,
        "draft": lead.draft is not None,
        "decision": decision.action if decision else None,
        "reason": decision.reason if decision and decision.reason else None,
        "decided_at": decision.at.isoformat() if decision else None,
        "decided_by": decision.by if decision else None,
        "ticket_key": decision.ticket_key if decision else None,
        "ticket_url": decision.ticket_url if decision else None,
    }


def _triage_json(result) -> str:
    """The whole triage as JSON, for `tessella triage --json`."""
    status = {r.signature: r for r in board.classify(result)}
    rows = [_json_row(sig, members, result.decisions.get(sig), status[sig])
            for sig, members in result.clusters.items()]
    return json.dumps({"failures": len(result.cases), "recalled": result.recalled,
                       "summary": board.headline(result, list(status.values())),
                       "clusters": rows}, indent=2)


def _clusters_table(result, decided: list[str]) -> Table:
    """The table of clusters: size, an example test, verdict and ticket."""
    table = Table(title=f"{len(result.cases)} failures → {len(result.clusters)} clusters "
                        f"({len(decided)} already decided"
                        + (f": {', '.join(decided)}" if decided else "") + ")")
    for col in ("Cluster", "Tests", "Example", "Screens", "Verdict", "Ticket"):
        table.add_column(col)
    for sig, members in result.clusters.items():
        v = members[0].verdict
        shots = sum(len(m.screenshots) for m in members)
        table.add_row(sig[:8], str(len(members)), members[0].title[:60], str(shots) if shots else "—",
                      f"{v.category} {v.confidence:.0%}" if v else "—",
                      ticket_cell(members[0], result.decisions.get(sig)))
    return table


def _board_summary(result) -> None:
    """Print the board headline and each cluster's status."""
    rows = board.classify(result)
    console.print(f"[bold]{board.headline(result, rows)}[/]", highlight=False)
    for r in rows:
        if r.status != board.Status.pending:
            console.print(f"  {r.signature[:8]}  {r.note}", highlight=False)


@app.command()
def triage(
    reports: list[str] = typer.Argument(None, help="Report folders/files (Playwright, Allure, pytest-html, JUnit)."),
    config_file: Path | None = CONFIG,
    no_rerun: bool = typer.Option(False, "--no-rerun", help="Use artifacts only (fast)."),
    no_model: bool = typer.Option(False, "--no-model", help="Collect and cluster only."),
    as_json: bool = typer.Option(False, "--json", help="Print the clusters as JSON, with each "
                                 "earlier decision and its ticket."),
):
    """Explain failures in this run's reports and fill the review queue."""
    s = settings(config_file, reports, models=not no_model)
    result = pipeline.triage(s, rerun=not no_rerun, use_model=not no_model)
    if as_json:
        print(_triage_json(result))
        offline_verdict()
        return
    decided = [_decided_label(sig, d) for sig, d in result.decisions.items()]
    console.print(_clusters_table(result, decided))
    _board_summary(result)
    if decided:
        sig, first = next(iter(result.decisions.items()))
        console.print("To review a decided failure again: tessella forget "
                      f"{first.ticket_key or sig[:8]}", highlight=False)
    if result.flows:
        console.print(f"{len(result.flows)} flow(s) collected from traces/HAR for probing.")
    offline_verdict()


@app.command()
def probe(
    traces: list[str] = typer.Argument(None, help="Playwright trace.zip files or HAR recordings."),
    config_file: Path | None = CONFIG,
    flow: str | None = typer.Option(None, help="Only probe the flow with this name."),
):
    """Plan how to explore recorded flows for bugs the tests missed. Sending the changed requests is planned, not built yet."""
    s = settings(config_file, traces=traces, models=False)
    flows = [f for f in collect_flows(s.inputs.traces, s.redact) if not flow or f.name == flow]
    others = [n for n in s.probe.identities if n != "user_a"] + ["anonymous"]
    store = Store(s.storage.path)
    for f in flows:
        link(f)
        planned = list(all_mutations(f, s.probe.mutators, others))
        store.record_probe(f.name, len(f.steps), len(f.variables),
                           dict(Counter(m.mutator for m in planned)))
        console.print(f"[bold]{f.name}[/]: {len(f.steps)} steps, {len(f.variables)} linked "
                      f"variables, {len(planned)} mutations planned")
    console.print("Tessella plans changes but does not send them. To find bugs in these "
                  "flows, run Schemathesis (`--report junit`) or OWASP ZAP (`-J report.json`) "
                  "and pass the report to `tessella triage`.")
