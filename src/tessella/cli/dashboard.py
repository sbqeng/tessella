"""The dashboard: serve it live (`queue`, `dashboard`, `review`) or write it as a file (`report`)."""

from __future__ import annotations

import socket
import threading
import webbrowser
from pathlib import Path
from typing import NoReturn

import typer

from tessella import config
from tessella import extras
from tessella import report as report_page
from tessella.ci import review as loader
from tessella.cli.common import CONFIG, app, console, settings
from tessella.memory.store import Store
from tessella.safety.fail_open import contained

PORT = 8484
PORT_OPTION = typer.Option(PORT, "--port", help="The dashboard's port; the test reports are served on the next one.")


def _serve(s: config.Settings, port: int, **options) -> None:
    """Start the dashboard server on `port`; `options` are the other Listen fields."""
    web = extras.dashboard()
    web.serve(s, web.Listen(port=port, **options))


@app.command()
def queue(config_file: Path | None = CONFIG, port: int = PORT_OPTION,  # noqa: PLR0913 - a Typer command: one parameter per option
          host: str = typer.Option("127.0.0.1", "--host", help="Listen address. Anything but "
                                   "this machine (e.g. 0.0.0.0 for a team) needs team.reviewers and HTTPS."),
          tls_cert: Path | None = typer.Option(None, "--tls-cert", help="Serve HTTPS with this certificate."),
          tls_key: Path | None = typer.Option(None, "--tls-key", help="... and this private key."),
          no_sign_in: bool = typer.Option(False, "--no-sign-in", help="Listen beyond loopback without reviewers. Only inside a container whose port is published to 127.0.0.1.")):
    """Open the dashboard: on this machine, or for a team with each reviewer signed in."""
    _serve(settings(config_file, models=False), port, host=host, tls_cert=str(tls_cert) if tls_cert else None,
           tls_key=str(tls_key) if tls_key else None, no_sign_in=no_sign_in)


app.command("dashboard", help="Open the dashboard. Same as tessella queue.")(queue)


@app.command()
def report(
    config_file: Path | None = CONFIG,
    out: Path = typer.Option(Path(".tessella/report.html"), "--out", "-o", help="Where to write the page."),
    open_it: bool = typer.Option(False, "--open", help="Open the page in your browser afterwards."),
    view: str = typer.Option("full", "--view", help="'full', or 'management' for the short page: headline, time saved, tickets, trend."),
):
    """Write an offline HTML dashboard of what Tessella has done: failures, clusters, reviews, models."""
    if view not in report_page.VIEWS:
        console.print(f"[yellow]Unknown view '{view}'.[/] Choose one of: {', '.join(report_page.VIEWS)}.")
        raise typer.Exit(1)
    # config.load, not settings(): building a report must not start an Ollama server.
    path = report_page.write(config.load(config_file), out, view=view)
    console.print(f"Report written to [bold]{path}[/]")
    if open_it:
        webbrowser.open(path.resolve().as_uri())


def _could_not_load(error: Exception) -> NoReturn:
    """Say in one line why a CI run could not be loaded (no traceback) and stop."""
    console.print(f"[red]Could not load that run:[/] {error}")
    raise typer.Exit(1)


def _running(port: int) -> bool:
    """Is something already listening on this port on this machine?"""
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@app.command()
def review(source: str | None = typer.Argument(None, help="Link to a CI run (GitHub, GitLab, Azure DevOps, Jenkins, CircleCI), or the downloaded tessella-db artifact. Omit to review what is already here."),
           case: str | None = typer.Option(None, "--case", help="Open this failure's card."),
           config_file: Path | None = CONFIG,
           port: int = PORT_OPTION,
           no_open: bool = typer.Option(False, "--no-open", help="Do not open the browser.")):
    """Bring a CI run's results here and open the review queue. After the download, everything works offline."""
    s = settings(config_file, models=False)
    if source:
        added = contained(lambda: loader.load(s, Store(s.storage.path), source), _could_not_load)
        console.print(f"Loaded: {added['cases']} new failure(s), {added['decisions']} decision(s).")
    url = f"http://127.0.0.1:{port}/" + (f"#case-{case}" if case else "")
    running = _running(port)
    if not no_open:
        threading.Timer(0 if running else 1.5, webbrowser.open, [url]).start()
    if running:
        console.print(f"The dashboard is already running: {url}")
        return
    console.print(f"Dashboard: {url}  Decisions are saved to [bold]{s.storage.decisions_file}[/]; commit it so CI knows them.")
    _serve(s, port)
