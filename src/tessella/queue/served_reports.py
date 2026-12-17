"""The HTML test reports Tessella reads (Allure, Playwright, pytest-html), served from their
own folders so a reviewer can open the original report next to the draft.

They are served on their own port (the dashboard's plus one), not by the dashboard itself. A
report holds whatever the tests attached, HTML pages included; on a different port it is a
different origin to the browser, so nothing in a report can read the dashboard or its form
token and decide or file tickets."""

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


def reports_address(dashboard_url, reports_port: int) -> str:
    """Where the report server answers, as the browser reached the dashboard: the same scheme
    and host name, on the reports' port."""
    host = dashboard_url.hostname or "127.0.0.1"
    host = f"[{host}]" if ":" in host else host  # an IPv6 address needs brackets in a URL
    return f"{dashboard_url.scheme}://{host}:{reports_port}"


def nav_link(i: int, folder: Path, base: str) -> dict:
    """The navbar link, on the report server at `base`: Allure opens on Categories, which lists
    every failed and broken test of the run, decided or not; other reports open on their front
    page."""
    name = _name(folder)
    if name == "Allure report":
        return {"url": f"{base}/reports/{i}/#categories", "name": "Allure: all failures"}
    return {"url": f"{base}/reports/{i}/", "name": name}


def allure_link(case: Case, dirs: list[Path], base: str) -> str | None:
    """This failure in the Allure report on the report server at `base`, from the report
    evidence's test-case file."""
    for ev in case.evidence:
        ref = Path(ev.ref or "")
        if ev.kind == "report" and ref.parent.name == "test-cases" and ref.suffix == ".json":
            folder = ref.parent.parent.parent.resolve()  # <report>/data/test-cases/<uid>.json
            if folder in dirs:
                return f"{base}/reports/{dirs.index(folder)}/#testresult/{ref.stem}"
    return None
