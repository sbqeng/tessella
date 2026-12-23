"""`tessella fix list|apply`: fixes the fixer agent checked, ready to put on a branch."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import typer
from rich.table import Table

from tessella import config
from tessella.cli.common import CONFIG, app, console
from tessella.draft.fixer_agent import target_of
from tessella.draft.patch import apply_diff
from tessella.memory.store import Store

fix_app = typer.Typer(help="Fixes the fixer agent checked, ready to put on a branch.", no_args_is_help=True)
app.add_typer(fix_app, name="fix")


def _fail(message: str) -> typer.Exit:
    """Print the reason and return the exit to raise."""
    console.print(message)
    return typer.Exit(1)


def _fixes(store: Store) -> list:
    """(case, ticket key) for every stored case whose draft carries a patch, newest first."""
    keys = {sig: d.ticket_key for sig, d in store.all_decisions() if d.ticket_key}
    seen, out = set(), []
    for case in reversed(store.all_cases()):
        if case.draft and case.draft.patch and case.signature not in seen:
            seen.add(case.signature)
            out.append((case, keys.get(case.signature)))
    return out


@fix_app.command("list")
def fix_list(config_file: Path | None = CONFIG):
    """Failures with a checked fix or test patch waiting to be applied."""
    rows = _fixes(Store(config.load(config_file).storage.path))
    if not rows:
        console.print("No fixes yet. Configure models.fixer (and fix.* for product bugs), then "
                      "run tessella triage.")
        return
    table = Table(title=f"{len(rows)} fix(es)")
    for col in ("Signature", "Ticket", "File", "Checked"):
        table.add_column(col)
    for case, key in rows:
        table.add_row(case.signature[:8], key or "—", target_of(case.draft.patch) or "?",
                      case.draft.patch_status)
    console.print(table)


class _Git:
    """git in one repository, refusing to start where it would lose work."""

    def __init__(self, repo: Path):
        self._bin, self._repo = shutil.which("git"), repo
        if not self._bin:
            raise _fail("[red]git is not installed.[/]")
        if self("rev-parse", "--show-toplevel").returncode != 0:
            raise _fail("[red]Not a git repository:[/] run `git init` and commit first.")
        if self("status", "--porcelain", "--untracked-files=no").stdout.strip():
            raise _fail("[red]You have uncommitted changes.[/] Commit or stash them first.")

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        """Run one git command in the repository and return what it did."""
        return subprocess.run([self._bin, "-C", str(self._repo), *args], capture_output=True, text=True)


def _one_fix(store: Store, which: str):
    """The one stored fix matching a ticket key or signature prefix. Exits when none or several
    match."""
    matches = [(c, k) for c, k in _fixes(store) if which == k or c.signature.startswith(which)]
    if len(matches) != 1:
        raise _fail(f"[yellow]{'No fix matches' if not matches else 'Several fixes match'} "
                    f"'{which}'.[/] Run `tessella fix list`.")
    return matches[0]


def _commit_message(case, key: str | None) -> str:
    """The commit message for a fix: its title, the root cause, how it was checked and the
    ticket."""
    title = (case.draft.title.split("] ", 1)[-1])[:60]
    return (f"Fix: {title}\n\n{case.draft.root_cause}\n\nChecked by Tessella: "
            f"{case.draft.patch_status}" + (f"\nTicket: {key}" if key else ""))


@fix_app.command("apply")
def fix_apply(which: str = typer.Argument(..., help="Ticket key (KAN-8) or signature prefix."),
              branch: str | None = typer.Option(None, "--branch", help="Branch name. Default: tessella/fix-<ticket or signature>."),
              config_file: Path | None = CONFIG):
    """Put a checked fix on a new git branch, as one commit. Never pushes; never touches a
    branch with uncommitted changes."""
    s = config.load(config_file)
    case, key = _one_fix(Store(s.storage.path), which)
    repo = Path(s.inputs.repo).resolve()
    git = _Git(repo)
    path = target_of(case.draft.patch)
    target = (repo / path).resolve() if path else None
    if target and not target.is_relative_to(repo):
        raise _fail(f"[red]Refused:[/] the fix names {path}, which is outside the repository.")
    patched = apply_diff(target.read_text(), case.draft.patch) if target and target.is_file() else None
    if patched is None:
        raise _fail(f"[red]The fix no longer applies to {path or 'its file'}[/]: the code "
                    "changed since it was checked. Run tessella triage again.")
    name = branch or f"tessella/fix-{(key or case.signature[:8]).lower()}"
    made = git("switch", "-c", name)
    if made.returncode != 0:
        raise _fail(f"[red]Could not create branch {name}:[/] {made.stderr.strip()}")
    target.write_text(patched)
    git("add", path)
    done = git("commit", "-q", "-m", _commit_message(case, key))
    if done.returncode != 0:
        raise _fail(f"[red]Commit failed:[/] {done.stderr.strip() or done.stdout.strip()}")
    console.print(f"Fix committed on branch [bold]{name}[/] ({path}). Review it with "
                  f"`git show {name}`; push and open a PR when you are happy. Nothing was pushed.")
