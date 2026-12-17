"""`tessella models`: choose, fetch and measure local models for this machine."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.table import Table

from tessella import config
from tessella.bundle import BundleError
from tessella.cli.common import CONFIG, app, console, local_models, settings
from tessella.cli.evaluation import eval_
from tessella.llm import local as local_llm
from tessella.llm import ollama as ollama_runtime
from tessella.safety import net
from tessella.safety.fail_open import contained, quietly
from tessella.setup import recommend as rec

models_app = typer.Typer(help="Choose and measure local models for this machine.", no_args_is_help=True)
app.add_typer(models_app, name="models")

_GPUS = {"nvidia": "NVIDIA", "amd": "AMD", "apple": "Apple silicon"}


def _pulled(settings: config.Settings) -> list[str] | None:
    """The models the reader's Ollama already has, or None if it can't be asked (then the
    recommendation is made without them)."""
    model = settings.models.reader
    if model.provider not in local_llm.OLLAMA_PROVIDERS:
        return None

    def listed() -> list[str]:
        """The names of the models the server lists."""
        with net.client(settings.network.allow, timeout=5) as client:
            tags = client.get(f"{local_llm.base_url(model)}/api/tags").json().get("models") or []
        return [tag.get("name", "") for tag in tags]

    return quietly("listing the pulled models", listed, None)


@models_app.command("recommend")
def models_recommend(config_file: Path | None = CONFIG):
    """Suggest the reader, vision and embedder models that fit this machine's memory."""
    hw = rec.detect()
    s = config.load(config_file)
    ms = s.models.reader
    gpu = _GPUS.get(hw.gpu or "", "none found")
    console.print(f"RAM {hw.ram_gb or 0:.0f} GB, {hw.cpus} CPU cores, GPU: {gpu}"
                  + (f" ({hw.vram_gb:.0f} GB)" if hw.vram_gb else ""))
    r = rec.recommend(hw, _pulled(s))
    for note in r.notes:
        console.print(f"  {note}")
    if r.reader:
        console.print("\nPut this in tessella.yaml (and add the server to network.allow):")
        print(r.yaml(local_llm.base_url(ms) if ms.provider in local_llm.OLLAMA_PROVIDERS
                     else local_llm.DEFAULT_URL))  # plain print: rich would wrap the yaml
        console.print("Then check speed with `tessella models bench` and accuracy with `tessella eval`.")


def _import_one(name: str, source: Path | None, s: config.Settings, target: Path) -> bool:
    """Copy one model into the project; False (and the reason printed) if it could not."""
    folder = source or ollama_runtime.find_installed(name)
    if folder is None:
        console.print(f"[red]{name}: not found in any Ollama models folder.[/] Pull it into "
                      f"the project instead: tessella models pull {name}")
        return False
    try:
        files, size = ollama_runtime.import_model(name, folder, s.ollama, s.inputs.repo)
    except PermissionError as exc:
        console.print(f"[red]{name}: cannot read {exc.filename}.[/] The system service's "
                      "files may need: sudo chmod -R a+rX /usr/share/ollama/.ollama/models")
        return False
    except BundleError as exc:
        console.print(f"[red]{exc}[/]")
        return False
    console.print(f"{name}: {files} file(s), {size / 2**30:.1f} GB copied from {folder} "
                  f"to {target}" if files else f"{name}: already in {target}")
    return True


@models_app.command("import")
def models_import(
    names: list[str] = typer.Argument(None, help="Models to copy, e.g. qwen3.5:4b. Default: the Ollama models your roles use."),
    source: Path | None = typer.Option(None, "--from", help="An Ollama models folder. Default: $OLLAMA_MODELS, then the system service's (/usr/share/ollama/.ollama/models), then ~/.ollama/models."),
    config_file: Path | None = CONFIG,
):
    """Copy models you already pulled with another Ollama into this project's .tessella/models,
    so the project's own server runs them. Nothing is downloaded."""
    s = config.load(config_file)
    target = ollama_runtime.models_dir(s.ollama, s.inputs.repo)
    copied = [_import_one(name, source, s, target) for name in names or local_models(s)]
    if not all(copied):
        raise typer.Exit(1)
    console.print(f"Models for this project are in {target}; the project's server "
                  f"(port {s.ollama.port}) runs them.")


@models_app.command("pull")
def models_pull(
    names: list[str] = typer.Argument(None, help="Models to download, e.g. qwen3.5:4b. Default: the Ollama models your roles use."),
    config_file: Path | None = CONFIG,
):
    """Download models from the Ollama library into this project's .tessella/models."""
    s = config.load(config_file)
    try:
        ollama_runtime.ensure_running(s.ollama, repo=s.inputs.repo)
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1)
    for name in names or local_models(s):
        ollama_runtime.pull(name, s.ollama, s.inputs.repo)


def _timed(reader, name: str, allow: list[str], runs: int) -> list[str]:
    """One model's speeds as table cells: load, prompt, reply and seconds per judgement."""
    speeds = rec.bench(reader.model_copy(update={"name": name}), allow, runs)
    return [_speed(speeds["load_s"]), _speed(speeds["prompt_tps"]), _speed(speeds["gen_tps"]),
            _speed(rec.estimate_seconds(speeds))]


def _failed_row(error: Exception) -> list[str]:
    """The table cells for a model that could not be timed, saying why."""
    return ["[red]failed[/]", f"{type(error).__name__}: {str(error)[:60]}", "", ""]


def _speed(value) -> str:
    """A speed with one decimal, or a dash when it was not measured."""
    return "—" if value is None else f"{value:.1f}"


@models_app.command("bench")
def models_bench(
    names: list[str] = typer.Argument(None, help="Ollama model names. Default: the configured reader (and vision, if different)."),
    runs: int = typer.Option(2, "--runs", "-n", min=1),
    golden: Path | None = typer.Option(None, "--golden", "-g", help="Also run `tessella eval` with this golden file."),
    config_file: Path | None = CONFIG,
):
    """Time each local model on this machine: load, prompt and generation speed."""
    s = settings(config_file, models=True)
    reader = s.models.reader
    if reader.provider not in local_llm.OLLAMA_PROVIDERS:
        console.print("[yellow]bench times Ollama models; the reader is not served by Ollama.[/]")
        raise typer.Exit(1)
    if not names:
        names = [reader.name] + [m.name for m in (s.models.vision,) if m and m.name != reader.name
                                 and m.provider in local_llm.OLLAMA_PROVIDERS]
    table = Table(title="Local model speed (a made-up failure; none of your data is sent)")
    for col in ("Model", "Load s", "Prompt tok/s", "Reply tok/s", "~s per judgement"):
        table.add_column(col)
    for name in names:  # one model failing still times the others
        table.add_row(name, *contained(lambda: _timed(reader, name, s.network.allow, runs), _failed_row))
    console.print(table)
    if golden:
        eval_(reports=None, golden=golden, model=names, runs=1, rerun=False, cache=False,
              as_json=False, show_prompts=False, min_accuracy=None, config_file=config_file)
