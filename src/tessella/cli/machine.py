"""Setting a machine up and checking it: `init`, `doctor`, `bundle`, `install`, `baseline`, `mcp`."""

from __future__ import annotations

import socket
from pathlib import Path

import typer

from tessella import __version__, config, mcp_server
from tessella.board import check as board_check
from tessella.safety import egress
from tessella.safety import net
from tessella import bundle as b
from tessella.cli.common import CONFIG, app, console, local_models, print_checks, settings
from tessella.llm import health as model_health
from tessella.llm import ollama as ollama_runtime
from tessella.llm import describe_roles
from tessella.investigate.visual import save_baseline
from tessella.setup import wizard

_PROBE_HOSTS = ("example.com", "1.1.1.1")


@app.command()
def init(target: Path | None = typer.Option(None, "--config", "-c", help="Where to write the config.")):
    """Interactively set up tessella.yaml: models, board, and the installs/pulls they need."""
    wizard.run(target)


@app.command()
def mcp(config_file: Path | None = CONFIG):
    """Serve cases, evidence and verdicts to a coding assistant over MCP (stdio). Read-only:
    nothing can be approved or filed through it. Needs `pip install tessella[mcp]`."""
    try:
        mcp_server.serve(config.load(config_file))
    except ImportError:
        console.print("[red]The MCP server needs the mcp extra:[/] pip install 'tessella[mcp]'")
        raise typer.Exit(1)


@app.command()
def bundle(  # noqa: PLR0913 - a Typer command: one parameter per option
    out: Path = typer.Option(Path("tessella-bundle.tar"), "--out", "-o", help="The bundle to write."),
    project: Path = typer.Option(Path("."), "--project", help="The Tessella source folder (has pyproject.toml)."),
    extras: str = typer.Option("queue,html,vision,mcp", "--extras", help="Optional parts to include, comma-separated."),
    model: list[str] = typer.Option(None, "--model", "-m", help="Ollama model to include; repeat. Default: the local Ollama models your roles use."),
    no_models: bool = typer.Option(False, "--no-models", help="Leave the model files out."),
    models_dir: Path | None = typer.Option(None, "--models-dir", help="Where those models are. Default: the project's .tessella/models (ollama.models_dir); with ollama.enabled false, $OLLAMA_MODELS or ~/.ollama/models."),
    python_version: str | None = typer.Option(None, "--python-version", help="Target Python, e.g. 3.12, when the offline machine differs from this one."),
    platform: str | None = typer.Option(None, "--platform", help="Target platform tag, e.g. manylinux2014_x86_64 or macosx_14_0_arm64."),
    ollama: Path | None = typer.Option(None, "--ollama", help="Also carry the Ollama program: its binary, or the Linux release .tgz."),
    config_file: Path | None = CONFIG,
):
    """Write one archive that installs Tessella, its dependencies and your local models on a
    machine with no internet. Needs the internet here (PyPI) to download the wheels."""
    s = config.load(config_file)
    names = [] if no_models else list(model or []) or local_models(s)
    if models_dir is None and s.ollama.enabled:
        models_dir = ollama_runtime.models_dir(s.ollama, s.inputs.repo)
    try:
        manifest = b.build(out, project.resolve(), [e for e in extras.split(",") if e], names,
                           models_dir, python_version, platform, ollama)
    except b.BundleError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1)
    wheels = sum(1 for f in manifest["files"] if f.startswith(b.WHEELHOUSE + "/"))
    size = out.stat().st_size / 2**20
    console.print(f"Wrote {out} ({size:,.0f} MB): {wheels} wheels for Python "
                  f"{manifest['python']} on {manifest['platform']}, models: "
                  f"{', '.join(names) or 'none'}{', Ollama' if ollama else ''}.")
    console.print(f"SHA-256 of the bundle: {b.sha256(out)} (compare it after copying)")
    console.print("On the offline machine: tar -xf the bundle, then "
                  "python3 tessella-bundle/install.py --venv .venv")


@app.command("install")
def install_(
    source: Path = typer.Option(..., "--from", help="The bundle written by `tessella bundle`."),
    venv: Path | None = typer.Option(None, "--venv", help="Create this virtual environment and install into it. Default: this Python."),
    models_dir: Path | None = typer.Option(None, "--models-dir", help="Where the project's Ollama server keeps models. Default: the project's .tessella/models."),
    ollama_dir: Path = typer.Option(Path(".tessella/bin"), "--ollama-dir", help="Where to put the Ollama program, if the bundle has one."),
):
    """Install or upgrade from an offline bundle. Every file is checked against the bundle's
    SHA-256 manifest first; nothing is installed if one does not match. No network is used."""
    if models_dir is None:
        models_dir = ollama_runtime.models_dir(config.OllamaLocal())
    try:
        b.install(source, venv=venv, models_dir=models_dir, ollama_dir=ollama_dir,
                  say=console.print)
    except b.BundleError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1)


@app.command()
def baseline(
    image: Path = typer.Argument(..., help="Screenshot from a green run."),
    test: str = typer.Option(..., "--test", help="Test title exactly as the report shows it."),
):
    """Save a green-run screenshot as the visual baseline for one test."""
    target = save_baseline(test, image)
    console.print(f"Baseline for [bold]{test}[/] saved to {target}")


@app.command()
def doctor(check_egress: bool = typer.Option(False, "--egress"),
           models: bool = typer.Option(False, "--models", help="Check each local model server: "
                                       "reachable, model pulled, images, context, memory."),
           board: bool = typer.Option(False, "--board", help="Check that approving can file to "
                                      "Jira/GitHub: sign-in, project, issue type. Files nothing."),
           config_file: Path | None = CONFIG):
    """Check the setup. --egress proves unexpected network calls are blocked; --models checks
    that every local model role can actually answer; --board that filing can work (exit code
    1 if a check fails)."""
    s = settings(config_file, models=models)
    _print_setup(s)
    if check_egress:
        _print_egress(s)
    if models:
        console.print("[bold]Model servers[/]")
        print_checks(model_health.check(s), lambda c: c.role)
    if board:
        console.print(f"[bold]Board ({s.board or 'not set'})[/]")
        print_checks(board_check.check(s), lambda c: c.name)


def _print_setup(settings: config.Settings) -> None:
    """Print the version, the allowlist, each model role and the data policy for cloud models."""
    console.print(f"tessella {__version__}; allowlist: {', '.join(settings.network.allow) or '(empty)'}")
    console.print("[bold]Model roles[/]")
    for role, desc in describe_roles(settings):
        console.print(f"  {role}: {desc}")
    policy = settings.data_policy
    console.print("[bold]Data policy for cloud models[/]")
    console.print(f"  may leave:    {', '.join(c for c in policy.may_leave if policy.allows(c)) or '(nothing)'}")
    console.print(f"  never leaves: {', '.join(policy.never_leaves)}")
    console.print(f"  audit log:    {policy.audit_log}{' (with payloads)' if policy.audit_payloads else ''}")


def _print_egress(settings: config.Settings) -> None:
    """Show that blocked hosts are blocked, through Tessella's client and, in offline mode, for
    any code."""
    console.print("[bold]Through Tessella's HTTP client[/]")
    for url, blocked in net.egress_report(settings.network.allow):
        mark = "[green]blocked[/]" if blocked else "[red]REACHABLE[/]"
        console.print(f"  {url}: {mark}")
    console.print("[bold]Any code in the process (raw sockets, DNS)[/]")
    if not egress.active():
        console.print("  [yellow]not guarded[/]: run with --offline (or TESSELLA_OFFLINE=1) "
                      "to refuse every non-loopback connection")
        return
    for host in _PROBE_HOSTS:
        try:
            socket.create_connection((host, 443), timeout=3).close()
            console.print(f"  {host}: [red]REACHABLE[/]")
        except net.EgressBlocked:
            console.print(f"  {host}: [green]blocked[/]")
        except OSError as exc:
            console.print(f"  {host}: [yellow]not reached ({exc})[/]")
    egress.attempts.clear()  # these were the test; they are not a leak
