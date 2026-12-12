"""What every command shares: the Typer app, the console, the global options and the settings."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import typer
from rich.console import Console

from tessella import config, runlog
from tessella.safety import egress
from tessella.llm import ollama as ollama_runtime
from tessella.llm import thinking
from tessella.llm.local import OLLAMA_PROVIDERS

app = typer.Typer(help="Tessella: your local quality investigator.", no_args_is_help=True)
console = Console()

CONFIG = typer.Option(None, "--config", "-c")
LOCAL_ROLES = ("reader", "vision", "fixer", "embedder")
_LOOPBACK = ("localhost", "127.0.0.1", "::1")


@app.callback()
def _main(offline: bool = typer.Option(
        False, "--offline", envvar="TESSELLA_OFFLINE",
        help="Refuse every network connection that is not loopback (or network.offline_allow), "
             "from any code in the process, and say so."),
        show_thinking: bool = typer.Option(
        False, "--show-thinking", envvar="TESSELLA_SHOW_THINKING",
        help="Turn thinking on for this run (think: true for every Ollama call, whatever the "
             "config says) and print each local model's thinking live on stderr while it "
             "answers; keep it in .tessella/thinking.jsonl."),
        verbose: bool = typer.Option(
        False, "--verbose", "-v",
        help="Print every log record of the run on stderr, not only warnings. Every run's "
             "full log is kept in .tessella/logs either way.")):
    """The options every command takes: offline mode, showing the model's thinking, and verbose
    logging."""
    runlog.console(verbose)
    if offline:
        egress.enable()
    if show_thinking:
        thinking.enable()


def offline_verdict(fail: bool = True) -> None:
    """In offline mode, say whether anything tried to reach the network. Exit 3 if so,
    so a CI job fails on the first attempt."""
    if not egress.active():
        return
    if egress.attempts:
        seen = ", ".join(dict.fromkeys(egress.attempts))
        console.print(f"[red]Offline mode: {len(egress.attempts)} connection attempt(s) "
                      f"refused:[/] {seen}")
        if fail:
            raise typer.Exit(3)
    else:
        console.print("[green]Offline mode: no connection left this machine.[/]")


def settings(config_file: Path | None, reports: list[str] | None = None,
             traces: list[str] | None = None, models: bool = False) -> config.Settings:
    """The settings; `models` also starts the project's Ollama server when a role uses it."""
    s = config.load(config_file)
    if egress.active() and s.network.offline_allow:
        egress.enable(s.network.offline_allow)
    if reports:
        s.inputs.reports = reports
    if traces:
        s.inputs.traces = traces
    if models:
        start_project_ollama(s)
    return s


def local_models(s: config.Settings) -> list[str]:
    """The Ollama models the roles use, each once."""
    roles = [s.models.get(r) for r in LOCAL_ROLES]
    return list(dict.fromkeys(ms.name for ms in roles
                              if ms is not None and ms.provider in OLLAMA_PROVIDERS))


def uses_project_ollama(s: config.Settings) -> bool:
    """Does any role call the project's own Ollama (its port on this machine)?"""
    if not s.ollama.enabled:
        return False
    for role in LOCAL_ROLES:
        ms = s.models.get(role)
        if ms is None or ms.provider not in OLLAMA_PROVIDERS or not ms.base_url:
            continue
        url = urlsplit(ms.base_url)
        if url.hostname in _LOOPBACK and url.port == s.ollama.port:
            return True
    return False


def start_project_ollama(s: config.Settings) -> None:
    """Start the project's Ollama server if a role uses it. If it cannot start, say why
    and carry on: model calls then fail one cluster at a time, and --no-model works."""
    if not uses_project_ollama(s):
        return
    try:
        ollama_runtime.ensure_running(s.ollama, repo=s.inputs.repo)
    except RuntimeError as exc:
        console.print(f"[yellow]Project model server not started:[/] {exc}")


def print_checks(checks, label) -> None:
    """One line per check; exit 1 if any failed."""
    for c in checks:
        mark = {True: "[green]ok[/]", False: "[red]FAIL[/]", None: "[yellow]note[/]"}[c.ok]
        console.print(f"  {label(c)}: {mark} {c.message}")
    if any(c.ok is False for c in checks):
        raise typer.Exit(1)
