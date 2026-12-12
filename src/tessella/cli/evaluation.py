"""`tessella eval`: how well the reader judges your failures, against a golden file."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.markup import escape
from rich.table import Table

from tessella.cli.common import CONFIG, app, console, settings
from tessella.measure import evaluate

_COLUMNS = ("Model", "Accuracy", "Unknown", "Brier", "Fields", "Facts", "s/cluster")


def _percent(share) -> str:
    """A share as a whole percentage, or a dash when there is none."""
    return "—" if share is None else f"{share:.0%}"


def _number(value, digits: int) -> str:
    """A number with `digits` decimals, or a dash when there is none."""
    return "—" if value is None else f"{value:.{digits}f}"


@app.command("eval")
def eval_(  # noqa: PLR0913 - a Typer command: one parameter per option
    reports: list[str] = typer.Argument(None, help="Report folders/files to judge. Default: inputs.reports."),
    golden: Path = typer.Option(Path("tessella.golden.yaml"), "--golden", "-g", help="The expected categories."),
    model: list[str] = typer.Option(None, "--model", "-m", help="Reader model name to try; repeat to compare. Default: the configured reader."),
    runs: int = typer.Option(1, "--runs", "-n", min=1, help="Judge each failure this many times."),
    rerun: bool = typer.Option(False, "--rerun/--no-rerun", help="Re-run failing tests as evidence (slow)."),
    cache: bool = typer.Option(False, "--cache", help="Reuse cached model replies (off: every run asks the model)."),
    as_json: bool = typer.Option(False, "--json", help="Print the full results as JSON."),
    show_prompts: bool = typer.Option(False, "--show-prompts", help="Also print every prompt sent and reply received, after each failure."),
    min_accuracy: float | None = typer.Option(None, "--min-accuracy", help="Exit 1 if any model scores below this (0 to 1)."),
    config_file: Path | None = CONFIG,
):
    """Measure how well the reader judges your failures, against a golden file. Writes nothing to the store."""
    try:
        entries = evaluate.load_golden(golden)
    except (OSError, ValueError) as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1)
    s = settings(config_file, reports, models=True)
    results = evaluate.run(s, entries, models=model or None, runs=runs, rerun=rerun, use_cache=cache)
    evaluate.append_history(results, golden, runs)
    evaluate.write_calls(results)
    if as_json:
        print(evaluate.as_json(results))
    else:
        _print_results(results, len(entries), runs, show_prompts)
    if min_accuracy is not None and any((r.metrics.get("accuracy") or 0) < min_accuracy for r in results):
        raise typer.Exit(1)


def _print_results(results, golden_count: int, runs: int, show_prompts: bool) -> None:
    """Print the scores table, the most common mix-ups, each failure, and where the details were
    written."""
    if results and results[0].missing:
        console.print(f"[yellow]No failure in these reports matches:[/] {', '.join(results[0].missing)}")
    console.print(_scores(results, golden_count, runs))
    mixups = [(result.model, pair, n) for result in results
              for pair, n in evaluate.confusion(result.results).most_common(5)]
    for model, (want, got), n in mixups:
        console.print(f"  {model}: expected {want}, got {got} ({n}x)")
    for r in results:
        _each_failure(r, runs, show_prompts)
    console.print(f"Appended to {evaluate.HISTORY}. Brier: 0 is perfectly calibrated, lower is better.")
    for r in results:
        console.print(f"Exact prompts and replies: {r.calls_path}")
    console.print("To review each failure and approve or reject its ticket, run `tessella queue`.")


def _scores(results, golden_count: int, runs: int) -> Table:
    """One row per model: accuracy, unknowns, calibration, fields, facts, speed and (over several
    runs) consistency."""
    judged = golden_count - len(results[0].missing) if results else 0
    table = Table(title=f"{judged} golden failures x {runs} run(s), prompts {evaluate.prompt_version()}")
    for col in _COLUMNS + (("Consistent",) if runs > 1 else ()):
        table.add_column(col, no_wrap=col == "Model")
    for r in results:
        m = r.metrics
        row = [r.model, _percent(m.get("accuracy")), _percent(m.get("unknown_rate")), _number(m.get("brier"), 2),
               _percent(m.get("field_completeness")), _percent(m.get("facts_hit_rate")),
               _number(m.get("seconds_per_cluster"), 1)]
        table.add_row(*row, *((_percent(m.get("consistency")),) if runs > 1 else ()))
    return table


def _each_failure(r, runs: int, show_prompts: bool) -> None:
    """The per-failure table for one model, and with --show-prompts each call it made."""
    table = Table(title=f"{r.model}: each failure", show_lines=True)
    table.add_column("Test", max_width=36, overflow="fold")
    table.add_column("Error", max_width=40, overflow="fold")
    table.add_column("Expected")
    table.add_column("Got")
    table.add_column("Confidence", justify="right")
    table.add_column("Root cause", max_width=50)
    table.add_column("s", justify="right")
    for g in r.results:
        mark = "[green]✓[/]" if g.correct else "[red]✗[/]"
        cited = f" [dim](cites {', '.join(str(i) for i in g.evidence_used)})[/]" if g.evidence_used else ""
        test = g.title or g.match
        table.add_row(escape(test) + (f" [dim](run {g.run})[/]" if runs > 1 else ""),
                      escape(g.error or "—"), g.expected, f"{mark} {g.got}",
                      f"{g.confidence:.2f}", escape(g.root_cause or "—") + cited,
                      f"{g.seconds:.1f}")
    console.print(table)
    if show_prompts:
        for g in r.results:
            console.print(f"[bold]── {escape(g.title or g.match)}{f' (run {g.run})' if runs > 1 else ''} ──[/]")
            _print_calls(evaluate.calls_for(r, g))


def _dim(text: str) -> None:
    """Print text dimmed, as is (no markup, no highlighting)."""
    console.print(text, style="dim", markup=False, highlight=False)


def _print_messages(messages: list[dict]) -> None:
    """Print each message of a call: its role, then its text (an image as its description)."""
    for message in messages:
        content = message["content"]
        if isinstance(content, list):
            content = "\n".join(part.get("text") or part.get("placeholder", "") for part in content)
        _dim(f"  [{message['role']}]")
        _dim(content)


def _print_calls(calls: list[dict]) -> None:
    """Print each model call of a failure: what was sent, the thinking and the reply."""
    if not calls:
        console.print("  [dim](no model call: a rule decided it)[/]")
    for i, c in enumerate(calls, 1):
        how = "cached reply" if c.get("cached") else f"{c.get('tokens', 0)} tokens, {c.get('seconds', 0)}s"
        console.print(f"[dim]call {i}: {c['role']} {c['model']} schema {c.get('schema') or '—'} ({how})[/]")
        _print_messages(c["messages"])
        if c.get("thinking"):
            _dim("  [thinking]")
            _dim(c["thinking"])
        _dim("  [reply]")
        _dim(c.get("error") or c.get("reply", ""))
