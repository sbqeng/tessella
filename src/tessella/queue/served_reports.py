"""The HTML test reports Tessella reads (Allure, Playwright, pytest-html), served from their
own folders so a reviewer can open the original report next to the draft."""

from __future__ import annotations

from pathlib import Path

from tessella.config import Settings
from tessella.models import Case


def report_dirs(settings: Settings) -> list[Path]:
    """Report folders from inputs.reports that hold an HTML report (an index.html)."""
    out = []
    for entry in settings.inputs.reports:
        p = Path(entry)
        if p.is_dir() and (p / "index.html").is_file() and p.resolve() not in out:
            out.append(p.resolve())
    return out


def _name(folder: Path) -> str:
    """What to call a report in the navbar, from its folder name."""
    name = folder.name.lower()
    if "allure" in name:
        return "Allure report"
    if "playwright" in name:
        return "Playwright report"
    return f"Test report ({folder.name})"


def nav_link(i: int, folder: Path) -> dict:
    """The navbar link: Allure opens on Categories, which lists every failed and broken
    test of the run, decided or not; other reports open on their front page."""
    name = _name(folder)
    if name == "Allure report":
        return {"url": f"/reports/{i}/#categories", "name": "Allure: all failures"}
    return {"url": f"/reports/{i}/", "name": name}


def allure_link(case: Case, dirs: list[Path]) -> str | None:
    """This failure in the Allure report, from the report evidence's test-case file."""
    for ev in case.evidence:
        ref = Path(ev.ref or "")
        if ev.kind == "report" and ref.parent.name == "test-cases" and ref.suffix == ".json":
            folder = ref.parent.parent.parent.resolve()  # <report>/data/test-cases/<uid>.json
            if folder in dirs:
                return f"/reports/{dirs.index(folder)}/#testresult/{ref.stem}"
    return None
