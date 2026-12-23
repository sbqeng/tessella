"""Check the ticket drafts in a Tessella database against the rules in CLAUDE.md: every draft has
all required fields, none says "Not available" where the evidence existed, its screenshots exist,
and its failure has not been merged with an unrelated one.

    venv/bin/python .claude/skills/ticket-draft-check/check_drafts.py [path/to/tessella.sqlite]

Default database: examples/demo_shop/.tessella/tessella.sqlite. Exits 1 on any finding."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

DEFAULT_DATABASE = "examples/demo_shop/.tessella/tessella.sqlite"
REQUIRED = ("description", "steps_to_reproduce", "actual_result", "expected_result", "environment",
            "root_cause", "suggested_fix")
GIVE_UP_TEXT = ("Not available", "Not determined by the model.")
DRAFTED = ("product_bug", "test_bug", "flaky")


def latest_cases(database: Path) -> list[dict]:
    """The cases of the latest triage run, each as its stored JSON."""
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
        latest = db.execute("SELECT at FROM runs ORDER BY at DESC LIMIT 1").fetchone()
        rows = db.execute("SELECT payload FROM cases WHERE created_at >= ?", (latest[0][:16],)).fetchall() if latest else []
    return [json.loads(payload) for payload, in rows]


def draft_problems(case: dict, home: Path) -> list[str]:
    """What is wrong with one case's draft: a missing draft or field, or an image missing on disk
    (a relative image path is relative to `home`, the folder holding .tessella)."""
    draft = case.get("draft") or {}
    verdict = case.get("verdict") or {}
    if verdict.get("category") not in DRAFTED:
        return []
    if not draft:
        return ["has a verdict that needs a draft, and none"]
    problems = [f"{name} is empty" for name in REQUIRED if not draft.get(name, "").strip()]
    problems += [f"screenshot missing on disk: {path}" for path in draft.get("images", [])
                 if not (home / path).is_file()]
    return problems


def draft_notes(case: dict) -> list[str]:
    """Fields that fell back to an explicit "not available" text. CLAUDE.md allows that, but each
    one is worth a look: was the information really not there?"""
    draft = case.get("draft") or {}
    return [f"{name} says '{draft[name]}'" for name in REQUIRED if draft.get(name, "").strip() in GIVE_UP_TEXT]


def merged_problems(cases: list[dict]) -> list[str]:
    """Clusters whose tests fail in different files at different lines: likely unrelated failures
    that share one signature, so one verdict."""
    by_signature: dict[str, set[str]] = {}
    for case in cases:
        by_signature.setdefault(case["signature"], set()).add(case["title"].split("#")[0])
    return [f"cluster {sig[:8]} joins tests from {len(modules)} different test files: {sorted(modules)}"
            for sig, modules in by_signature.items() if len(modules) > 1]


def main() -> int:
    """Print every problem found in the latest run's drafts, and return 1 if there were any."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("database", nargs="?", default=DEFAULT_DATABASE)
    database = Path(parser.parse_args().database).resolve()
    cases = latest_cases(database)
    found = [f"{case['title']}: {problem}" for case in cases for problem in draft_problems(case, database.parent.parent)]
    found += merged_problems(cases)
    notes = [f"{case['title']}: {note}" for case in cases for note in draft_notes(case)]
    print(f"{len(cases)} failures in the latest run, {len(found)} problems, {len(notes)} notes.")
    print(*[f"  PROBLEM {line}" for line in found], *[f"  note    {line}" for line in notes], sep="\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
