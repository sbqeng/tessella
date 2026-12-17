"""Bring a CI run's results to this machine: download them, merge them into the local store and
put the screenshots where the queue can show them. Everything after this works offline.

`load` takes a link to the run, or a file or folder someone downloaded (any other CI)."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from tessella.ci import artifacts as ci_artifacts
from tessella.config import Settings
from tessella.memory import decisions_file
from tessella.memory.store import Store


def describe(run: str) -> str:
    """Where this link would download from. Raises ValueError for a link it cannot read."""
    return ci_artifacts.host_of(run)


def _imported_ids(database: Path) -> list[str]:
    """The ids of the cases in the downloaded database, read without changing the file."""
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as other:
        return [row[0] for row in other.execute("SELECT id FROM cases")]


def _adopt_screenshots(folder: Path, store: Store, settings: Settings) -> None:
    """Copy the run's screenshots next to the store and point its cases at the copies. An image
    path the run names but did not send is dropped: it would point at a file on this machine."""
    screenshots = Path(settings.storage.path).parent / "screenshots"
    for case_id in _imported_ids(folder / ci_artifacts.DATABASE):
        case = store.get_case(case_id)
        if case is not None:
            _adopt_case_screenshots(case, folder / "screenshots" / case_id, screenshots)
            store.save_case(case)


def _adopt_case_screenshots(case, images: Path, screenshots: Path) -> None:
    """Copy one case's images into its folder under `screenshots` and point the case, its
    evidence and its draft at the copies. Paths outside `screenshots` are dropped."""
    home = screenshots / case.id
    if images.is_dir():
        home.mkdir(parents=True, exist_ok=True)
        for image in (path for path in images.iterdir() if path.is_file()):
            shutil.copy2(image, home / image.name)

    def here(path: str | None) -> str | None:
        """The copy in `home` of an image the case names, a path already kept next to the store,
        or None for any other path."""
        if not path:
            return None
        if Path(path).resolve().is_relative_to(screenshots.resolve()):
            return path
        copy = home / Path(path).name
        return str(copy) if copy.is_file() else None

    case.screenshots = [kept for kept in map(here, case.screenshots) if kept]
    for evidence in case.evidence:
        evidence.image = here(evidence.image)
    if case.draft:
        case.draft.images = [kept for kept in map(here, case.draft.images) if kept]


def load(settings: Settings, store: Store, source: str) -> dict[str, int]:
    """Download or open `source` and add it to the store. Returns rows added per table."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        ci_artifacts.fetch(source, folder, settings.network.allow)
        added = store.merge_from(folder / ci_artifacts.DATABASE)
        decisions_file.load(settings, store)  # teammates' decisions, from the repository
        _adopt_screenshots(folder, store, settings)
    return added
