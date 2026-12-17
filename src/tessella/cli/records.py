"""What Tessella remembers: decisions, outcomes, timings, and the copies made of them."""

from __future__ import annotations

import shutil
from pathlib import Path

import typer
from rich.table import Table

from tessella import config
from tessella.board import outcomes
from tessella.cli.common import CONFIG, app, console, settings
from tessella.measure import calibrate as cal
from tessella.measure import dataset
from tessella.memory import decisions_file, vectors
from tessella.memory.store import ManualSample, Store


def _store(config_file: Path | None) -> Store:
    """The store the config names, opened without starting a model server."""
    # config.load, not settings(): these commands never start an Ollama server.
    return Store(config.load(config_file).storage.path)


@app.command()
def sync(config_file: Path | None = CONFIG):
    """Check what happened to the Jira tickets Tessella filed (fixed, closed as not a bug, ...). Read-only."""
    s = config.load(config_file)
    store = Store(s.storage.path)
    if not store.filed_tickets():
        console.print("No Jira tickets filed yet, so there is nothing to check.")
        return
    if not (s.jira.url and s.jira.token):
        console.print("[yellow]Jira is not configured (jira.url, and the environment variable named "
                      "by jira.token_env), so no ticket was checked.[/]")
        raise typer.Exit(1)
    result = outcomes.sync(s, store)
    console.print(f"Checked {result['checked']} ticket(s), {result['changed']} changed"
                  + (f"; {result['skipped']} could not be read and keep their last status."
                     if result["skipped"] else "."))
    counts: dict[str, int] = {}
    for o in store.outcomes():
        counts[o["outcome"]] = counts.get(o["outcome"], 0) + 1
    for name in outcomes.OUTCOMES:
        if counts.get(name):
            console.print(f"  {outcomes.LABELS[name]}: {counts[name]}")


@app.command()
def merge(
    other: Path = typer.Argument(..., help="Another tessella.sqlite: a CI artifact or a teammate's copy."),
    config_file: Path | None = CONFIG,
):
    """Bring another Tessella database into this one: new failures, decisions, runs, timings. Adding the same file twice changes nothing."""
    try:
        added = _store(config_file).merge_from(other)
    except (FileNotFoundError, ValueError) as e:
        console.print(f"[yellow]{e}[/]")
        raise typer.Exit(1)
    shown = {k: v for k, v in added.items() if v}
    console.print("Merged: " + (", ".join(f"{v} {k}" for k, v in shown.items()) if shown
                                else "nothing new in that file."))


@app.command()
def snapshot(out: Path = typer.Argument(Path(".tessella/ci-export"), help="Folder to write."),
             config_file: Path | None = CONFIG):
    """Copy the database and its screenshots into one folder, for CI to publish as an artifact named tessella-db."""
    s = config.load(config_file)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    Store(s.storage.path).snapshot(out / "tessella.sqlite")
    shots = Path(s.storage.path).parent / "screenshots"
    if shots.is_dir():
        shutil.copytree(shots, out / "screenshots")
    console.print(f"Snapshot written to [bold]{out}[/]")


@app.command()
def calibrate(  # noqa: PLR0913 - a Typer command: one parameter per option
    signature: str | None = typer.Argument(None, help="Cluster to time (signature or prefix). Default: the next one you have not seen in the queue."),
    minutes: float | None = typer.Option(None, "--minutes", help="Record a time you already know, instead of using the stopwatch."),
    no_ticket: bool = typer.Option(False, "--no-ticket", help="With --minutes: that investigation did not end in a ticket."),
    note: str = typer.Option("", "--note", help="With --minutes: where the time comes from."),
    show: bool = typer.Option(False, "--list", help="Show the recorded samples and the baseline they give."),
    config_file: Path | None = CONFIG,
):
    """Time a manual investigation so the report's "time saved" uses your team's numbers."""
    store = _store(config_file)
    if show:
        _show_samples(store)
    elif minutes is not None:
        _record_minutes(store, minutes, not no_ticket, note, signature)
    else:
        _time_one(store, signature)


def _show_samples(store: Store) -> None:
    """Print the timed investigations and the medians they give."""
    info = cal.summary(store)
    if not info["samples"]:
        console.print("No samples yet. Run [bold]tessella calibrate[/] to time one.")
        return
    table = Table(title="Timed manual investigations")
    for col in ("When", "Minutes", "Ended in", "Source", "Note"):
        table.add_column(col)
    for s in info["samples"]:
        table.add_row(s["at"][:16].replace("T", " "), f"{s['seconds'] / 60:.1f}",
                      "a ticket" if s["filed"] else "no ticket", s["source"], s["note"])
    console.print(table)
    for key, label in (("ticket", "ending in a ticket"), ("other", "ending without one")):
        part = info[key]
        console.print(f"Median {label}: "
                      + (f"{part['median_min']} min from {part['n']}" if part["n"] else "no samples, the report assumes a default"))
    console.print("Five or more samples of a kind give a steady median.")


def _record_minutes(store: Store, minutes: float, filed: bool, note: str, signature: str | None) -> None:
    """Record a time the person already knows. Exits on a bad value."""
    try:
        cal.record_minutes(store, minutes, filed=filed, note=note, signature=signature)
    except ValueError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1)
    console.print(f"Recorded {minutes:g} min ({'ended in a ticket' if filed else 'no ticket'}).")


def _time_one(store: Store, signature: str | None) -> None:
    """Time a person investigating one failure by hand, with a stopwatch, and record it."""
    case = cal.pick(store, signature)
    if case is None:
        console.print("No cluster left to time. Run [bold]tessella triage[/] first, or pass "
                      "`--minutes` to record a time you already know.")
        raise typer.Exit(1)

    def plain(text: str) -> None:
        """Print text as is: stack traces hold [brackets] rich would read as markup."""
        console.print(text, markup=False, highlight=False)  # stack traces hold [brackets]

    try:
        result = cal.time_manual(case, ask=input, say=plain)
    except (EOFError, KeyboardInterrupt):
        console.print("\nCancelled, nothing recorded.")
        raise typer.Exit(1)
    if result is None:
        console.print("Cancelled, nothing recorded.")
        return
    seconds, filed, why = result
    store.add_manual_sample(ManualSample(seconds, filed, signature=case.signature, note=why, source="timer"))
    total = len(store.manual_samples())
    console.print(f"Recorded {seconds / 60:.1f} min ({'ended in a ticket' if filed else 'no ticket'}). "
                  f"{total} sample{'s' if total != 1 else ''} so far; five of each kind give a steady median.")


def _list_decisions(decided: dict[str, tuple[str, str | None]]) -> None:
    """Print every recorded decision, and how to drop one."""
    if not decided:
        console.print("No recorded decisions.")
        return
    table = Table(title=f"{len(decided)} recorded decision(s)")
    for col in ("Signature", "Action", "Ticket"):
        table.add_column(col)
    for sig, (action, key) in decided.items():
        table.add_row(sig, action, key or "—")
    console.print(table)
    console.print("Drop one with [bold]tessella forget <signature|ticket>[/].")


@app.command()
def forget(
    which: str | None = typer.Argument(None, help="Signature (full or prefix) or ticket key to drop. Omit to list all recorded decisions."),
    config_file: Path | None = CONFIG,
):
    """List recorded decisions, or drop one so its failure returns to the review queue."""
    s = settings(config_file, models=False)
    store = Store(s.storage.path)
    decided: dict[str, tuple[str, str | None]] = {}
    for case, d in store.recent_decisions(limit=1000):
        decided.setdefault(case.signature, (d.action, d.ticket_key))
    if not which:
        _list_decisions(decided)
        return
    matches = {sig: v for sig, v in decided.items()
               if which == v[1] or sig == which or sig.startswith(which)}
    if not matches:
        console.print(f"[yellow]No decision matches '{which}'.[/] Run `tessella forget` to list them.")
        raise typer.Exit(1)
    if len(matches) > 1:
        console.print(f"[yellow]'{which}' matches several signatures:[/] {', '.join(matches)}")
        raise typer.Exit(1)
    sig, (action, key) = next(iter(matches.items()))
    store.forget(sig)
    decisions_file.remove(s, sig)
    console.print(f"Forgot {sig} ({action}{', ' + key if key else ''}). "
                  "It returns to the queue on the next triage or queue load.")


@app.command()
def export(out: Path = typer.Option(Path("tests/tessella"), "-o")):
    """PLANNED, not built yet: export regression tests from approved probe findings."""
    console.print(f"[yellow]Planned, not built yet: would write tests to {out}[/]")


@app.command()
def reindex(config_file: Path | None = CONFIG):
    """Embed reviewed failures for similarity recall: after adding an embedder, a merge, or a model change."""
    s = settings(config_file, models=True)
    try:
        result = vectors.reindex(s, Store(s.storage.path))
    except ValueError as exc:
        console.print(f"[yellow]{exc}[/]")
        raise typer.Exit(1)
    console.print(f"Embedded {result['embedded']} reviewed failure(s) with {result['model']}.")


@app.command("export-dataset")
def export_dataset(
    out: Path = typer.Option(Path(".tessella/dataset.jsonl"), "--out", "-o"),
    config_file: Path | None = CONFIG,
):
    """Write reviewed decisions as a chat-format JSONL dataset, for fine-tuning a local model."""
    s = config.load(config_file)
    counts = dataset.export(s, Store(s.storage.path), out)
    console.print(f"Wrote {counts['written']} example(s) to {out} ({counts['corrected']} correct the "
                  f"model; {counts['skipped']} decision(s) name no category and were left out).")
    console.print("[yellow]It holds redacted log lines and test source: keep it on your machine.[/]")
