"""`tessella init`: the first-run setup. It asks a few questions, writes tessella.yaml, then
installs the extras and pulls the models the answers need."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

from rich.console import Console
from rich.prompt import Confirm, IntPrompt, Prompt

from tessella.config import LOCAL_PROVIDERS, Inputs, OllamaLocal, Rerun
from tessella.llm import ollama as ollama_runtime

EXTRA_MODULES = {"llm": "litellm", "queue": "fastapi", "vision": "PIL"}


def _extra_installed(extra: str) -> bool:
    """Is this optional part of Tessella installed?"""
    return importlib.util.find_spec(EXTRA_MODULES[extra]) is not None


def _install_extra(console: Console, extra: str) -> None:
    """Offer to pip install an optional part that is missing."""
    if _extra_installed(extra):
        return
    if not Confirm.ask(f"Install tessella[{extra}]?", default=True):
        console.print(f"[yellow]Skipped tessella[{extra}] — install later with "
                       f"`pip install tessella[{extra}]`.[/]")
        return
    subprocess.run([sys.executable, "-m", "pip", "install", f"tessella[{extra}]"], check=True)


def _ask_model(console: Console, role: str, default_name: str = "qwen3.5:4b") -> tuple[dict, bool]:
    """Ask which model a role uses. Returns its settings for tessella.yaml, and whether it runs on a
    local Ollama."""
    local = Confirm.ask(f"Run the {role} role locally with Ollama?", default=True)
    if local:
        scope = Prompt.ask(
            f"Store {role}'s model in this project (.tessella/models) or use your "
            "existing global Ollama install?",
            choices=["project", "global"], default="project",
        )
        name = Prompt.ask(f"Model name for {role}", default=default_name)
        model = {"provider": "ollama_chat", "name": name}
        if scope == "global":  # the default base_url is the project's own server
            model["base_url"] = "http://localhost:11434"
        return model, scope == "project"
    provider = Prompt.ask(f"Provider for {role} (litellm-style, e.g. anthropic, openai)")
    name = Prompt.ask(f"Model name for {role}")
    base_url = Prompt.ask(f"Base URL for {role} (blank for the provider's default)", default="")
    console.print(f"[yellow]Remember to export the {provider} API key env var yourself — "
                  "it never goes in tessella.yaml.[/]")
    model = {"provider": provider, "name": name}
    if base_url:
        model["base_url"] = base_url
    return model, False


PROJECT_OLLAMA_PORT = 11435
PROJECT_MODELS_DIR = ".tessella/models"


def _model_lines(role: str, model: dict | None) -> list[str]:
    """One model role as tessella.yaml lines, or nothing when the role is not set."""
    if not model:
        return []
    lines = [f"  {role}:", f"    provider: {model['provider']}", f"    name: {model['name']}"]
    return lines + ([f"    base_url: {model['base_url']}"] if "base_url" in model else [])


def _ollama_lines(answers: dict) -> list[str]:
    """The ollama: block: the project's own server, or off (a global Ollama or no local model)."""
    if not answers.get("ollama_enabled"):
        return ["ollama:", "  enabled: false", ""]
    return ["ollama:", "  enabled: true", f"  port: {answers['ollama_port']}",
            f"  models_dir: {answers['ollama_models_dir']!r}", ""]


def _board_lines(answers: dict) -> list[str]:
    """The board: setting and its jira: or github: block, or nothing without a board."""
    board = answers.get("board")
    if not board:
        return []
    if board == "jira":
        j = answers["jira"]
        detail = f"jira: {{ url: {j['url']}, project: {j['project']}, token_env: {j['token_env']} }}"
    else:
        g = answers["github"]
        labels = f", labels: {g['labels']!r}" if g.get("labels") else ""
        detail = f"github: {{ repo: {g['repo']}, token_env: {g['token_env']}{labels} }}"
    return [f"board: {board}", detail, ""]


def _render_yaml(answers: dict) -> str:
    """tessella.yaml from the answers to the setup questions."""
    lines = [
        "# Written by `tessella init`. Secrets always come from environment variables.",
        "inputs:", f"  reports: {answers['reports']!r}", f"  traces: {answers['traces']!r}",
        "  repo: .", "",
        "models:", *_model_lines("reader", answers["reader"]), *_model_lines("vision", answers.get("vision")),
        "", "rerun:", f"  command: {answers['rerun_command']!r}", f"  attempts: {answers['rerun_attempts']}", "",
        *_ollama_lines(answers), *_board_lines(answers),
        "network:", f"  allow: {answers['network_allow']!r}", "",
    ]
    return "\n".join(lines)


def _ask_inputs(console: Console) -> dict:
    """Where the reports and traces are, and how to re-run a test."""
    console.print("[bold]Inputs[/]")
    defaults = Inputs()
    reports = Prompt.ask("Report path(s)/glob(s), comma-separated", default=",".join(defaults.reports))
    traces = Prompt.ask("Trace path(s)/glob(s), comma-separated", default=",".join(defaults.traces))
    console.print("[bold]Rerun[/]")
    rerun_defaults = Rerun()
    return {"reports": [r.strip() for r in reports.split(",")],
            "traces": [t.strip() for t in traces.split(",")],
            "rerun_command": Prompt.ask("Rerun command", default=rerun_defaults.command),
            "rerun_attempts": IntPrompt.ask("Rerun attempts", default=rerun_defaults.attempts)}


def _ask_models(console: Console) -> tuple[dict, dict | None, bool]:
    """The reader and vision roles, and whether either runs on the project's own Ollama."""
    console.print("[bold]Models[/]")
    reader, reader_local = _ask_model(console, "reader")
    if Confirm.ask("Use the same setup for the vision role?", default=True):
        return reader, dict(reader), reader_local
    if Confirm.ask("Configure a vision role at all?", default=False):
        vision, vision_local = _ask_model(console, "vision")
        return reader, vision, reader_local or vision_local
    return reader, None, reader_local


def _use_project_ollama(console: Console, reader: dict, vision: dict | None) -> None:
    """Point the roles at the project's own Ollama, start it and pull their models."""
    url = f"http://127.0.0.1:{PROJECT_OLLAMA_PORT}"
    for model in (m for m in (reader, vision) if m):
        model["base_url"] = url
    if not ollama_runtime.binary_available():
        console.print("[red]Ollama isn't installed.[/] Install it from https://ollama.com/download, "
                      "then rerun `tessella init` (or pull the models yourself later).")
        return
    console.print(f"Starting a project-scoped Ollama server on port {PROJECT_OLLAMA_PORT} "
                  f"(models under {PROJECT_MODELS_DIR})...")
    ollama = OllamaLocal(enabled=True, port=PROJECT_OLLAMA_PORT, models_dir=PROJECT_MODELS_DIR)
    ollama_runtime.ensure_running(ollama)
    for name in sorted({m["name"] for m in (reader, vision) if m}):
        console.print(f"Pulling {name}...")
        ollama_runtime.pull(name, ollama)


def _ask_board(console: Console) -> dict:
    """Where approved tickets go, its settings, and the host to add to the allowlist."""
    console.print("[bold]Board[/]")
    board = Prompt.ask("File approved tickets to", choices=["none", "jira", "github"], default="none")
    if board == "jira":
        url = Prompt.ask("Jira URL")
        jira = {"url": url, "project": Prompt.ask("Jira project key"),
                "token_env": Prompt.ask("Env var holding the Jira API token", default="JIRA_TOKEN")}
        return {"board": "jira", "jira": jira, "github": None,
                "host": url.split("//", 1)[-1].split("/", 1)[0]}
    if board == "github":
        github = {"repo": Prompt.ask("GitHub repo (owner/repo)"),
                  "token_env": Prompt.ask("Env var holding the GitHub token", default="GITHUB_TOKEN")}
        labels = Prompt.ask("Labels, comma-separated (blank for none)", default="")
        github["labels"] = [label.strip() for label in labels.split(",") if label.strip()]
        return {"board": "github", "jira": None, "github": github, "host": "api.github.com"}
    return {"board": None, "jira": None, "github": None, "host": None}


def _install_extras(console: Console, reader: dict, vision: dict | None) -> None:
    """Offer the optional parts the answers need: LiteLLM for a cloud role, the dashboard, vision."""
    console.print("[bold]Dependencies[/]")
    if any(role and role["provider"] not in LOCAL_PROVIDERS for role in (reader, vision)):
        _install_extra(console, "llm")  # cloud roles only: local models are called directly
    if Confirm.ask("Set up the review queue (tessella queue) now?", default=True):
        _install_extra(console, "queue")
    if vision:
        _install_extra(console, "vision")


def run(target: Path | None = None) -> None:
    """`tessella init`: ask the setup questions, write tessella.yaml, and install and pull what
    it needs."""
    console = Console()
    target = target or Path("tessella.yaml")
    if target.exists() and not Confirm.ask(f"Overwrite existing {target}?", default=False):
        console.print("Aborted.")
        return
    answers = _ask_inputs(console)
    reader, vision, project_ollama = _ask_models(console)
    # The project's Ollama is spelled 127.0.0.1 here, as in the roles' base_url.
    network_allow = [f"127.0.0.1:{PROJECT_OLLAMA_PORT}"] if project_ollama else ["localhost:11434"]
    if project_ollama:
        _use_project_ollama(console, reader, vision)
    board = _ask_board(console)
    host = board.pop("host")
    if host:
        network_allow.append(host)
    _install_extras(console, reader, vision)
    answers |= {"reader": reader, "vision": vision, "ollama_enabled": project_ollama,
                "ollama_port": PROJECT_OLLAMA_PORT, "ollama_models_dir": PROJECT_MODELS_DIR,
                "network_allow": network_allow, **board}
    target.write_text(_render_yaml(answers))
    console.print(f"\n[green]Wrote {target}.[/]")
    if project_ollama:
        console.print(f"Project Ollama server: http://127.0.0.1:{PROJECT_OLLAMA_PORT} "
                      f"(models in {PROJECT_MODELS_DIR})")
    console.print("Next: [bold]tessella triage[/] or [bold]tessella queue[/]")
