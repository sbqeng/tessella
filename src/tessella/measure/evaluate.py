"""`tessella eval`: how well a model judges your failures, measured against a golden file.

A golden file names failures and the category a human gave them:

    cases:
      - match: test_cancel_paid_discounted_order   # part of the test name or id
        category: product_bug
        facts: [refund]                            # optional: words a good diagnosis mentions

Eval collects and clusters the reports, gathers evidence once per cluster, then judges each
cluster `runs` times with every model asked for. It never writes to the store, never uses
recall or few-shot memory (they would grade the team's history, not the model), and skips
the reply cache unless asked, so repeated runs really ask the model again.

Results go to the terminal and are appended to an eval history file with a hash of the
prompts, so a change to a prompt or a model shows up as a change in the numbers. Every model
call the run makes is kept exactly as sent and answered (CallLog) and written to
`.tessella/eval_runs/<UTC time>-<model>.jsonl`, one file per model.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from tessella import collect, llm
from tessella.cluster import cluster
from tessella.config import Settings
from tessella.investigate import gather
from tessella.models import Case, Category, Verdict
from tessella.safety.fail_open import contained, quietly
from tessella.verdict import judging, prompts

TICKET_FIELDS = ("actual_result", "expected_result", "steps_to_reproduce", "suggested_fix")
HISTORY = ".tessella/eval_history.jsonl"
EVAL_RUNS = ".tessella/eval_runs"


@dataclass
class Golden:
    """One expected answer: the failure it matches by name, its right category, and facts a good
    diagnosis mentions."""

    match: str
    category: Category
    facts: list[str] = field(default_factory=list)

    def matches(self, case: Case) -> bool:
        """Does this failure's title or test id contain the entry's match text?"""
        needle = self.match.lower()
        return needle in case.title.lower() or needle in case.test_id.lower()


def load_golden(path: str | Path) -> list[Golden]:
    """The entries of a golden file. Raises ValueError for an empty file or an entry without
    match and category."""
    data = yaml.safe_load(Path(path).read_text()) or {}
    entries = data.get("cases") if isinstance(data, dict) else data
    if not entries:
        raise ValueError(f"{path} has no `cases:` entries")
    out = []
    for e in entries:
        if not e.get("match") or not e.get("category"):
            raise ValueError(f"every golden entry needs `match` and `category`: {e}")
        out.append(Golden(str(e["match"]), Category(e["category"]),
                          [str(f) for f in e.get("facts") or []]))
    return out


def prompt_version() -> str:
    """A short hash of every prompt the reader sees, so history shows when prompts changed."""
    text = f"{prompts.CLASSIFY_SYSTEM}\n{prompts.TICKET_SYSTEM}\n{prompts.SYSTEM}"
    return hashlib.sha256(text.encode()).hexdigest()[:12]


@dataclass
class Graded:
    """One golden entry, judged once."""

    match: str
    expected: str
    got: str
    confidence: float
    seconds: float
    fields: float | None = None  # share of ticket fields filled, for correct bug verdicts
    facts: float | None = None  # share of golden facts the diagnosis mentions
    root_cause: str = ""
    # What was judged, for the per-failure table: never part of metrics or history.
    title: str = ""
    test_id: str = ""
    error: str = ""  # the case's failure message, first 200 characters
    evidence_used: list[int] = field(default_factory=list)
    model: str = ""
    run: int = 1

    @property
    def correct(self) -> bool:
        """Did the model pick the expected category?"""
        return self.got == self.expected


def grade(golden: Golden, verdict: Verdict | None, seconds: float, case: Case | None = None) -> Graded:
    """How one verdict scores against its golden entry: right or wrong, ticket fields filled,
    facts mentioned. The caller names the model and the run."""
    verdict = verdict or Verdict(category=Category.unknown, confidence=0.0, root_cause="no verdict")
    graded = Graded(golden.match, golden.category.value, verdict.category.value, verdict.confidence,
                    seconds, root_cause=verdict.root_cause[:200],
                    evidence_used=list(verdict.evidence_used))
    if case is not None:
        graded.title, graded.test_id, graded.error = case.title, case.test_id, case.message[:200]
    if graded.correct and verdict.category in (Category.product_bug, Category.test_bug):
        filled = sum(1 for f in TICKET_FIELDS if getattr(verdict, f).strip())
        graded.fields = filled / len(TICKET_FIELDS)
    if golden.facts:
        text = " ".join([verdict.root_cause, *(getattr(verdict, f) for f in TICKET_FIELDS)]).lower()
        graded.facts = sum(1 for f in golden.facts if f.lower() in text) / len(golden.facts)
    return graded


def _mean(xs: list[float]) -> float | None:
    """The average, rounded, or None for no values."""
    return round(sum(xs) / len(xs), 3) if xs else None


def metrics(results: list[Graded], runs: int) -> dict:
    """Accuracy (unknown counts as wrong), unknown rate, Brier score of the stated confidence
    (0 is perfect; lower is better calibrated), ticket field completeness, facts hit rate,
    seconds per judgement, and how often all runs of one failure agreed."""
    n = len(results)
    if not n:
        return {"graded": 0}
    by_case: dict[str, list[str]] = {}
    for r in results:
        by_case.setdefault(r.match, []).append(r.got)
    out = {
        "graded": n,
        "accuracy": round(sum(r.correct for r in results) / n, 3),
        "unknown_rate": round(sum(r.got == Category.unknown for r in results) / n, 3),
        "brier": round(sum((r.confidence - r.correct) ** 2 for r in results) / n, 3),
        "field_completeness": _mean([r.fields for r in results if r.fields is not None]),
        "facts_hit_rate": _mean([r.facts for r in results if r.facts is not None]),
        "seconds_per_cluster": _mean([r.seconds for r in results]),
    }
    if runs > 1:
        out["consistency"] = round(sum(len(set(v)) == 1 for v in by_case.values())
                                   / len(by_case), 3)
    return out


@dataclass
class EvalResult:
    """One model's results on the golden file: its metrics, each graded answer and every call it
    made."""

    model: str
    metrics: dict
    results: list[Graded]
    missing: list[str]  # golden entries no failure in the reports matched
    calls: list[dict] = field(default_factory=list)  # every model call, see CallLog
    calls_path: str = ""  # where write_calls put them


class CallLog:
    """Every model call made while one golden failure is judged, tagged with that failure
    and run. Installed as llm.eval_recorder for the eval run only."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.tag: dict = {}

    def add(self, call: dict) -> None:
        """Keep one model call, tagged with the failure and run it belongs to."""
        self.calls.append({"at": datetime.now(UTC).isoformat(timespec="seconds"), **self.tag,
                           **call})


def _with_reader(settings: Settings, name: str | None) -> Settings:
    """A copy of the settings with the reader model swapped for `name`."""
    s = settings.model_copy(deep=True)
    if name:
        s.models.reader.name = name
    return s


def _targets(base: Settings, golden: list[Golden]) -> tuple[list[tuple[Golden, Case]], list[str]]:
    """Each golden entry with the lead failure of the cluster it matches, and the entries no
    failure in the reports matched."""
    clusters = cluster(collect.collect_cases(base.inputs.reports, base.redact))
    targets, missing = [], []
    for entry in golden:
        lead = next((members[0] for members in clusters.values()
                     if any(entry.matches(case) for case in members)), None)
        if lead is None:
            missing.append(entry.match)
        else:
            targets.append((entry, lead))
    return targets, missing


def _gather_evidence(targets: list[tuple[Golden, Case]], base: Settings, rerun: bool) -> None:
    """Gather each lead's evidence once, so every model is judged on the same input. A lead
    whose evidence cannot be gathered is judged on what it has."""
    for lead in {id(lead): lead for _, lead in targets}.values():
        quietly(f"gathering evidence for {lead.title}", lambda: gather.gather(lead, base, rerun), None)


@dataclass
class _Judging:
    """One model judging the golden failures: its settings, its label in the results, whether
    failing tests are re-run, the clock that times each judgement and the log of its calls."""

    settings: Settings
    label: str
    rerun: bool
    clock: Callable[[], float]
    call_log: CallLog

    def all(self, targets: list[tuple[Golden, Case]], runs: int) -> list[Graded]:
        """Every target judged `runs` times, graded."""
        results = []
        for run_number in range(1, runs + 1):
            results += [self.one(entry, lead, run_number) for entry, lead in targets]
        return results

    def one(self, entry: Golden, lead: Case, run_number: int) -> Graded:
        """One judgement of a copy of the lead, graded against its golden entry."""
        self.call_log.tag = {"golden": entry.match, "test": lead.title, "run": run_number}
        case = lead.model_copy(deep=True)
        started = self.clock()
        verdict = contained(lambda: judging.judge(case, self.settings, use_model=True, rerun=self.rerun),
                            judging.failed)
        graded = grade(entry, verdict, self.clock() - started, lead)
        graded.model, graded.run = self.label, run_number
        return graded


def run(settings: Settings, golden: list[Golden], models: list[str] | None = None,  # noqa: PLR0913 - the options of `tessella eval`
        runs: int = 1, rerun: bool = False, use_cache: bool = False,
        clock=time.monotonic) -> list[EvalResult]:
    """Judge every golden failure `runs` times with each model (default: the configured
    reader). Evidence is gathered once and shared, so models are compared on the same input."""
    base = settings.model_copy(deep=True)
    if not use_cache:
        base.cache.enabled = False
    targets, missing = _targets(base, golden)
    _gather_evidence(targets, base, rerun)
    out = []
    for name in models or [None]:
        model_settings = _with_reader(base, name)
        reader = model_settings.models.reader
        label = f"{reader.provider}/{reader.name}"
        if targets:
            judging.warm_models(model_settings)
        call_log = CallLog()
        token = llm.eval_recorder.set(call_log.add)
        try:
            results = _Judging(model_settings, label, rerun, clock, call_log).all(targets, runs)
        finally:
            llm.eval_recorder.reset(token)
        out.append(EvalResult(label, metrics(results, runs), results, missing, call_log.calls))
    return out


def calls_for(result: EvalResult, r: Graded) -> list[dict]:
    """The model calls made while judging `r`, in order."""
    return [c for c in result.calls if (c.get("golden"), c.get("run")) == (r.match, r.run)]


def write_calls(results: list[EvalResult], folder: str | Path = EVAL_RUNS) -> list[Path]:
    """One jsonl file per model with every call it was sent, exactly. Sets calls_path."""
    d = Path(folder)
    d.mkdir(parents=True, exist_ok=True)
    at = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    paths = []
    for result in results:
        path = (d / f"{at}-{re.sub(r'[^A-Za-z0-9._-]+', '_', result.model)}.jsonl").resolve()
        path.write_text("".join(json.dumps(call) + "\n" for call in result.calls))
        result.calls_path = str(path)
        paths.append(path)
    return paths


def append_history(results: list[EvalResult], golden_path: str | Path, runs: int,
                   path: str | Path = HISTORY) -> None:
    """Add each model's metrics to the eval history file, with the prompt version."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    at = datetime.now(UTC).isoformat(timespec="seconds")
    version = prompt_version()
    with p.open("a") as f:
        for r in results:
            f.write(json.dumps({"at": at, "model": r.model, "golden": str(golden_path),
                                "runs": runs, "prompt_version": version, **r.metrics}) + "\n")


def as_json(results: list[EvalResult]) -> str:
    """The results as JSON, for `tessella eval --json`."""
    return json.dumps([{"model": r.model, "metrics": r.metrics, "missing": r.missing,
                        "prompt_version": prompt_version(), "calls_file": r.calls_path,
                        "results": [asdict(g) | {"correct": g.correct} for g in r.results]}
                       for r in results], indent=2)


def confusion(results: list[Graded]) -> Counter:
    """(expected, got) pairs that were wrong, most common first."""
    return Counter((r.expected, r.got) for r in results if not r.correct)
